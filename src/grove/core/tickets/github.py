"""GitHub Issues provider.

Wire facts (GitHub REST, ``api.github.com`` or an Enterprise ``/api/v3`` root):
auth is ``Authorization: Bearer <pat>`` plus the versioned ``Accept`` header;
``GET /issues?filter=assigned&state=open`` returns the authenticated user's
assigned issues across repos (scoped to ``owner/repo`` client-side);
``GET /repos/{owner}/{repo}/issues/{number}`` fetches one. The numeric ``number``
is the canonical key. Pull requests come back on the issues endpoint too — they
carry a ``pull_request`` member, which ``list_assigned`` drops so only real
issues reach the assigned listing (a PR arrives by explicit attach or branch
parse instead), and which ``_infer_kind`` reads so a single-issue read of a PR
number still reports ``kind="pull_request"``.

``GET /repos/{owner}/{repo}/pulls/{number}`` is the pulls namespace
``get_pull_request`` uses: only it carries the merge state, so a merged PR
normalizes to ``status="merged"`` rather than the ``closed`` the issues
endpoint reports.

Assignees: GitHub ships a dedicated ADDITIVE sub-resource —
``POST/DELETE /repos/{owner}/{repo}/issues/{number}/assignees`` with
``{"assignees": [login]}`` adds/removes without touching the others — so the
write is one round-trip here where Gitea needs a read-modify-write of its whole
``assignees`` array. That asymmetry is the forge difference this layer exists to
absorb. ``GET /user`` answers who the token is.

Comment I/O: ``GET/POST /repos/{owner}/{repo}/issues/{number}/comments``
lists/creates; ``PATCH /repos/{owner}/{repo}/issues/comments/{id}`` edits by
comment id alone; ``POST .../issues/comments/{id}/reactions`` with
``{"content": ...}`` reacts — no preview media type needed, reactions have
been GA on the stable REST API for years. The comment payload shape
(``id``/``body``/``user``/``created_at``) mirrors Gitea's, but is normalized
here rather than shared, matching this file's existing per-provider ``_to_ref``
precedent.
"""

from __future__ import annotations

import itertools
from collections.abc import Mapping
from dataclasses import replace
from typing import Any, ClassVar

import httpx

from grove.core.config import GitHubTicketConfig
from grove.core.contracts.tickets import (
    TicketComment,
    TicketKind,
    TicketProviderName,
    TicketReactionKind,
    TicketRef,
)
from grove.core.errors import TicketProviderError
from grove.core.tickets.provider import (
    CommitCheck,
    CommitChecks,
    NumberTicketProvider,
    TicketState,
    TicketThread,
)


class GitHubProvider(NumberTicketProvider):
    """GitHub Issues, bound to one ``GitHubTicketConfig``."""

    name: ClassVar[TicketProviderName] = "github"
    label: ClassVar[str] = "GitHub"
    builtin_prefixes: ClassVar[tuple[str, ...]] = ("gh",)
    checks_supported: ClassVar[bool] = True
    comments_supported: ClassVar[bool] = True
    assignees_supported: ClassVar[bool] = True
    body_supported: ClassVar[bool] = True
    branch_view_segment: ClassVar[str] = "tree"
    viewer_path: ClassVar[str] = "/user"
    PAGE_SIZE: ClassVar[int] = 100
    """GitHub's largest ``per_page``; a list is one request until it outgrows this."""

    def __init__(
        self,
        cfg: GitHubTicketConfig,
        *,
        env: Mapping[str, str],
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        super().__init__(
            base_url=cfg.base_url.rstrip("/"),
            headers={
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
            token_env=cfg.token_env,
            env=env,
            transport=transport,
            branch_prefix=cfg.branch_prefix,
        )
        self._owner = cfg.owner
        self._repo = cfg.repo

    def auth_headers(self, token: str) -> dict[str, str]:
        """GitHub's bearer scheme, composed per request."""
        return {"Authorization": f"Bearer {token}"}

    @property
    def context(self) -> str | None:
        return f"{self._owner}/{self._repo}" if self._owner and self._repo else None

    def list_assigned(self, *, status: str | None = None) -> list[TicketRef]:
        params = {"filter": "assigned", "state": status or "open", "per_page": "50"}
        payload = self._request("GET", "/issues", params=params)
        issues = payload if isinstance(payload, list) else []
        scope = self.context
        refs: list[TicketRef] = []
        for issue in issues:
            if not isinstance(issue, dict) or "pull_request" in issue:
                continue
            if scope is not None and self._repo_full_name(issue) not in (scope, None):
                continue
            refs.append(self._to_ref(issue))
        return refs

    def get_ticket(self, ticket_id: str) -> TicketRef:
        owner, repo = self._scoped("fetch a ticket by id")
        path = f"/repos/{owner}/{repo}/issues/{ticket_id}"
        payload = self._request("GET", path)
        if not isinstance(payload, dict):
            raise TicketProviderError(f"github returned an unexpected shape for issue {ticket_id}")
        return self._to_ref(payload)

    def get_pull_request(self, ticket_id: str) -> TicketRef:
        """One pull request from the ``pulls`` namespace — the PR-only metadata.

        ``merged`` is a boolean only the pulls endpoint sets; the issues
        endpoint's ``pull_request`` member carries just ``merged_at``. Either
        way a merged PR normalizes to ``status="merged"``, never ``closed``.
        """
        owner, repo = self._scoped("fetch a pull request by id")
        path = f"/repos/{owner}/{repo}/pulls/{ticket_id}"
        payload = self._request("GET", path)
        if not isinstance(payload, dict):
            raise TicketProviderError(f"github returned an unexpected shape for pull {ticket_id}")
        return self._to_ref(payload, kind="pull_request")

    def get_commit_checks(self, owner: str, repo: str, sha: str) -> CommitChecks:
        """Combine Checks API runs and legacy commit statuses for one SHA."""
        checks_payload = self._request(
            "GET", f"/repos/{owner}/{repo}/commits/{sha}/check-runs", params={"per_page": "100"}
        )
        statuses_payload = self._request("GET", f"/repos/{owner}/{repo}/commits/{sha}/status")
        if not isinstance(checks_payload, dict) or not isinstance(statuses_payload, dict):
            raise TicketProviderError(
                f"github returned an unexpected shape for commit {sha} checks"
            )
        runs = checks_payload.get("check_runs")
        statuses = statuses_payload.get("statuses")
        if not isinstance(runs, list) or not isinstance(statuses, list):
            raise TicketProviderError(
                f"github returned an unexpected checks shape for commit {sha}"
            )
        checks = tuple(
            [
                CommitCheck(
                    name=str(run.get("name") or "unnamed check"),
                    state=str(run.get("conclusion") or run.get("status") or "pending").lower(),
                    url=str(run["details_url"]) if run.get("details_url") else None,
                )
                for run in runs
                if isinstance(run, dict)
            ]
            + [
                CommitCheck(
                    name=str(status.get("context") or "unnamed status"),
                    state=str(status.get("state") or "pending").lower(),
                    url=str(status["target_url"]) if status.get("target_url") else None,
                )
                for status in statuses
                if isinstance(status, dict)
            ]
        )
        running_states = {"pending", "queued", "in_progress", "running"}
        return CommitChecks(
            checks=checks,
            running=any(check.state in running_states for check in checks),
            url=next((check.url for check in checks if check.url), None),
        )

    def read_thread(self, ticket_id: str) -> TicketThread:
        """The issue plus its whole comment thread — two GETs, one answer."""
        owner, repo = self._scoped("read a ticket thread")
        payload = self._request("GET", f"/repos/{owner}/{repo}/issues/{ticket_id}")
        if not isinstance(payload, dict):
            raise TicketProviderError(f"github returned an unexpected shape for issue {ticket_id}")
        return TicketThread(
            ref=self._to_ref(payload),
            body=payload.get("body") or "",
            comments=tuple(self.list_comments(ticket_id)),
        )

    # ─── body read/write ────────────────────────────────────────────────────

    def read_body(self, ticket_id: str) -> str:
        owner, repo = self._scoped("read a ticket body")
        payload = self._request("GET", f"/repos/{owner}/{repo}/issues/{ticket_id}")
        if not isinstance(payload, dict):
            raise TicketProviderError(f"github returned an unexpected shape for issue {ticket_id}")
        return str(payload.get("body") or "")

    def update_body(self, ticket_id: str, body: str) -> None:
        owner, repo = self._scoped("update a ticket body")
        self._request(
            "PATCH", f"/repos/{owner}/{repo}/issues/{ticket_id}", json_body={"body": body}
        )

    # ─── assignee writes (one additive round-trip; no read needed) ───────────

    def assign_self(self, ticket_id: str) -> bool:
        """Add the bot, and report whether THIS call is what added it.

        The additive endpoint answers with the issue, not with what changed, so
        the "was it already there" fact has to come from a read — one this arm
        would not otherwise make. It is worth the round-trip because the caller
        uses the answer to decide whether it may later UNASSIGN: without it,
        Grove cannot tell its own assignment from a human's and would eventually
        undo somebody else's.
        """
        owner, repo = self._scoped("change assignees")
        login = self.viewer_login()
        payload = self._request("GET", f"/repos/{owner}/{repo}/issues/{ticket_id}")
        already = isinstance(payload, dict) and login in self.assignee_logins(payload)
        if already:
            return False
        self._assignees(ticket_id, "POST")
        return True

    def unassign_self(self, ticket_id: str) -> None:
        self._assignees(ticket_id, "DELETE")

    def _assignees(self, ticket_id: str, method: str) -> None:
        """POST adds, DELETE removes — both leave every other assignee alone.

        No read-then-write here: GitHub's sub-resource is already additive, so
        re-assigning an account that is on the ticket is a no-op upstream.
        """
        owner, repo = self._scoped("change assignees")
        path = f"/repos/{owner}/{repo}/issues/{ticket_id}/assignees"
        self._request(method, path, json_body={"assignees": [self.viewer_login()]})

    # ─── comment I/O ────────────────────────────────────────────────────────

    def read_state(self, ticket_id: str, kind: TicketKind) -> TicketState:
        """The shared one-GET read, plus the submitted reviews on a pull request.

        GitHub's ``comments`` counts conversation comments only; a review and its
        inline comments never move it, so without this an AI reviewer's review
        never reached the ticket watch. Every inline comment belongs to a review,
        so counting reviews covers both.
        """
        state = super().read_state(ticket_id, kind)
        if kind != "pull_request" or state.comment_count is None:
            return state
        return replace(state, comment_count=state.comment_count + len(self.list_reviews(ticket_id)))

    def list_comments(self, ticket_id: str) -> list[TicketComment]:
        owner, repo = self._scoped("list comments")
        comments = self._paged(f"/repos/{owner}/{repo}/issues/{ticket_id}/comments")
        return [self._to_comment(c) for c in comments]

    def list_reviews(self, ticket_id: str) -> list[TicketComment]:
        """Submitted reviews only: a ``PENDING`` one is a private draft nobody else can see."""
        owner, repo = self._scoped("list reviews")
        reviews = self._paged(f"/repos/{owner}/{repo}/pulls/{ticket_id}/reviews")
        return [self._review_to_comment(r) for r in reviews if r.get("state") != "PENDING"]

    def list_review_comments(self, ticket_id: str) -> dict[str, list[TicketComment]]:
        """Every inline comment on the pull request, grouped by its review.

        One listing for the whole pull request, because GitHub has no cheaper
        way to ask for several reviews' comments at once.

        Args:
            ticket_id: The pull request number.

        Returns:
            Review id to its inline comments, oldest first, each body opening
            with ``path:line``.
        """
        owner, repo = self._scoped("list review comments")
        grouped: dict[str, list[TicketComment]] = {}
        for raw in self._paged(f"/repos/{owner}/{repo}/pulls/{ticket_id}/comments"):
            review = raw.get("pull_request_review_id")
            if review is None:
                continue
            # A comment on a line the diff no longer has keeps only its original line.
            line = raw.get("line") or raw.get("original_line")
            where = (
                f"{raw.get('path') or 'file'}:{line}" if line else str(raw.get("path") or "file")
            )
            comment = self._to_comment(raw)
            grouped.setdefault(str(review), []).append(
                comment.model_copy(update={"body": f"`{where}` {comment.body}"})
            )
        return grouped

    def _paged(self, path: str) -> list[dict[str, Any]]:
        """Every item of a list endpoint, oldest first; by default GitHub sends only 30."""
        items: list[dict[str, Any]] = []
        for page in itertools.count(1):
            payload = self._request(
                "GET", path, params={"per_page": str(self.PAGE_SIZE), "page": str(page)}
            )
            batch = payload if isinstance(payload, list) else []
            items.extend(item for item in batch if isinstance(item, dict))
            if len(batch) < self.PAGE_SIZE:
                return items
        return items

    def post_comment(self, ticket_id: str, body: str) -> TicketComment:
        owner, repo = self._scoped("post a comment")
        path = f"/repos/{owner}/{repo}/issues/{ticket_id}/comments"
        payload = self._request("POST", path, json_body={"body": body})
        if not isinstance(payload, dict):
            raise TicketProviderError("github returned an unexpected shape for a posted comment")
        return self._to_comment(payload)

    def edit_comment(self, comment_id: str, body: str) -> None:
        owner, repo = self._scoped("edit a comment")
        path = f"/repos/{owner}/{repo}/issues/comments/{comment_id}"
        self._request("PATCH", path, json_body={"body": body})

    def react(self, comment_id: str, reaction: TicketReactionKind) -> None:
        owner, repo = self._scoped("react to a comment")
        path = f"/repos/{owner}/{repo}/issues/comments/{comment_id}/reactions"
        self._request("POST", path, json_body={"content": reaction})

    # ─── shape normalization ────────────────────────────────────────────────

    def _scoped(self, op: str) -> tuple[str, str]:
        """(owner, repo) for a per-repo endpoint — raises if either is unset."""
        if not (self._owner and self._repo):
            raise TicketProviderError(f"github provider needs owner+repo configured to {op}")
        return self._owner, self._repo

    def _to_ref(self, issue: dict[str, Any], *, kind: TicketKind | None = None) -> TicketRef:
        return TicketRef(
            provider="github",
            id=str(issue.get("number", "")),
            kind=kind or self._infer_kind(issue),
            title=issue.get("title") or None,
            url=issue.get("html_url") or None,
            status=self._status(issue),
            draft=bool(issue.get("draft")),
            assignee=self._assignee(issue),
        )

    @staticmethod
    def _infer_kind(issue: dict[str, Any]) -> TicketKind:
        """PR-ness off an *issues* payload: GitHub adds a ``pull_request`` key.

        The same discriminator ``list_assigned`` uses to drop PRs from the
        assigned listing — read once here so ``get_ticket`` on a PR number
        reports what it actually fetched instead of calling it an issue.
        """
        return "pull_request" if "pull_request" in issue else "issue"

    @staticmethod
    def _status(issue: dict[str, Any]) -> str | None:
        """``merged`` beats the bare ``open``/``closed`` state.

        ``merged`` is a boolean on the pulls payload; a PR read through the
        issues endpoint carries only ``pull_request.merged_at``. Both checked,
        since either shape can reach here.
        """
        meta = issue.get("pull_request")
        merged = issue.get("merged") or issue.get("merged_at")
        if isinstance(meta, dict):
            merged = merged or meta.get("merged") or meta.get("merged_at")
        if merged:
            return "merged"
        return issue.get("state") or None

    @staticmethod
    def _assignee(issue: dict[str, Any]) -> str | None:
        assignee = issue.get("assignee")
        if isinstance(assignee, dict) and assignee.get("login"):
            return str(assignee["login"])
        assignees = issue.get("assignees")
        if isinstance(assignees, list):
            for entry in assignees:
                if isinstance(entry, dict) and entry.get("login"):
                    return str(entry["login"])
        return None

    @staticmethod
    def _repo_full_name(issue: dict[str, Any]) -> str | None:
        # The list endpoint nests a `repository`; the single-issue endpoint
        # doesn't, but `repository_url` ends with `/repos/{owner}/{repo}`.
        repo = issue.get("repository")
        if isinstance(repo, dict) and isinstance(repo.get("full_name"), str):
            return str(repo["full_name"])
        url = issue.get("repository_url")
        if isinstance(url, str) and "/repos/" in url:
            return url.split("/repos/", 1)[1]
        return None

    @staticmethod
    def _to_comment(comment: dict[str, Any]) -> TicketComment:
        user = comment.get("user")
        return TicketComment(
            id=str(comment.get("id", "")),
            body=comment.get("body") or "",
            author=user.get("login") if isinstance(user, dict) else None,
            created_at=comment.get("created_at") or None,
        )

    @classmethod
    def _review_to_comment(cls, review: dict[str, Any]) -> TicketComment:
        """A review as a thread entry; a body-less one (a thread reply, a bare approval) says so."""
        state = str(review.get("state") or "commented").lower().replace("_", " ")
        comment = cls._to_comment({**review, "created_at": review.get("submitted_at")})
        if comment.body:
            return comment
        return comment.model_copy(
            update={"body": f"Submitted a review ({state}); see its inline comments."}
        )


__all__ = ["GitHubProvider"]

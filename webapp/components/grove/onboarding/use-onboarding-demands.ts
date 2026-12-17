"use client";

import { useEffect, useRef } from "react";

import { useAnnotationUi } from "@/components/grove/annotation";
import { shellTransition } from "@/components/grove/shell/shell-motion";
import { fileFromStaged } from "@/lib/grove/adapters/attachments";
import type { LaunchSubmit } from "@/lib/grove/runtime/launch";
import { useOnboardingUi, type OnboardingDemand } from "./onboarding-store";
import { DEMO_PROMPTS, SAMPLE_IMAGE_NAME, SAMPLE_IMAGE_URL } from "./steps";

const LANDING_KINDS = ["prompt", "reset"] as const;

/**
 * The landing page's one subscription to the tour.
 *
 * A demand is consumed exactly once, in the order the tour posts it, against
 * the composer's own API — the same `addFiles`, `setPrompt` and annotation
 * store a user click reaches. Nothing here bypasses a refusal or a size cap:
 * the sample image goes through `addFiles` like any picked file.
 *
 * `reset` is the tour tidying up after itself: its own prompts are cleared so a
 * brief the tour wrote is never sent by accident, and only those — a brief the
 * user typed before starting the tour is theirs and stays. The staged sample
 * image and any marks on it stay too; a reader who just learned to annotate
 * may want to send exactly that.
 */
export function useOnboardingDemands(launch: LaunchSubmit): void {
  const demand = useOnboardingUi((state) => state.demand);
  const take = useOnboardingUi((state) => state.take);
  const openAnnotator = useAnnotationUi((state) => state.open);
  const closeAnnotator = useAnnotationUi((state) => state.close);
  // The brief is TYPED, quickly, so the stop reads as "you write here".
  const typing = useRef(0);
  const stopTyping = (): void => window.clearInterval(typing.current);
  useEffect(() => stopTyping, []);

  // The annotation demand lasts for the stop. Leaving it cancels a slow fetch
  // or a pending opening, including when the reader goes Back instead of Next.
  const { attachments, addFiles, replaceFile } = launch;
  const sampleIndex = attachments.findIndex((file) => file.name === SAMPLE_IMAGE_NAME);
  const sample = attachments[sampleIndex];
  useEffect(() => {
    if (demand?.kind !== "annotate") return;
    stopTyping();
    if (!sample) {
      const controller = new AbortController();
      void fetch(SAMPLE_IMAGE_URL, { signal: controller.signal })
        .then(async (response) => {
          if (!response.ok) return;
          const blob = await response.blob();
          if (!controller.signal.aborted) await addFiles([new File([blob], SAMPLE_IMAGE_NAME, { type: blob.type })]);
        })
        // The composer stays highlighted and navigable if the demo is unavailable.
        .catch(() => undefined);
      return () => controller.abort();
    }
    let active = true;
    shellTransition(() => {
      if (!active) return;
      openAnnotator({
        file: fileFromStaged(sample),
        onSave: (annotated) => void replaceFile(sampleIndex, annotated),
      });
    });
    return () => {
      active = false;
      if (useAnnotationUi.getState().request?.file.name === SAMPLE_IMAGE_NAME) shellTransition(closeAnnotator);
    };
  }, [demand, sample, sampleIndex, addFiles, replaceFile, openAnnotator, closeAnnotator]);

  useEffect(() => {
    const mine = take(LANDING_KINDS);
    if (!mine) return;
    switch (mine.kind) {
      case "prompt": {
        stopTyping();
        if (launch.prompt === mine.text) return;
        if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
          launch.setPrompt(mine.text);
          return;
        }
        let shown = 0;
        typing.current = window.setInterval(() => {
          shown = Math.min(mine.text.length, shown + 3);
          launch.setPrompt(mine.text.slice(0, shown));
          if (shown === mine.text.length) stopTyping();
        }, 16);
        return;
      }
      case "reset": {
        stopTyping();
        // A prefix counts: the tour may have been closed mid-typing.
        if (launch.prompt && DEMO_PROMPTS.some((text) => text.startsWith(launch.prompt))) launch.setPrompt("");
        return;
      }
    }
    // `demand` is read only to re-run when a new one lands; `take` decides.
  }, [demand, launch, take]);
}

/**
 * The workspace page's subscriptions: the same one-demand-one-consumer shape,
 * split by owner. The page owns the pane and the work tab; the composer owns
 * its text and mounts later, under the thread's runtime. A demand nobody has
 * taken yet stays in the store until its owner mounts — which is what lets
 * "navigate to the workspace and pick a tab" be one step.
 */
export function useWorkspaceOnboardingDemands<K extends OnboardingDemand["kind"]>(
  kinds: readonly K[],
  apply: (demand: Extract<OnboardingDemand, { kind: K }>) => void,
): void {
  const demand = useOnboardingUi((state) => state.demand);
  const take = useOnboardingUi((state) => state.take);
  useEffect(() => {
    const mine = take(kinds);
    if (mine) apply(mine);
    // `demand` is read only to re-run when a new one lands; `take` decides.
  }, [apply, demand, kinds, take]);
}

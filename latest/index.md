---
title: Grove
template: app.html
# Skip documentation libraries and load the search index only on demand.
defer_vendor_scripts: true
extra_css:
  - stylesheets/grove-landing.css?v=41
---

<header class="grove-landing__header dark">
    <a class="grove-landing__brand" href="." aria-label="Grove home">
      <img src="img/grove-logo.svg" alt="" width="24" height="24">
      <span>Grove</span>
    </a>
    <nav class="grove-landing__nav" aria-label="Primary navigation">
      <a class="grove-landing__nav-link" href="home/">Docs</a>
      <a class="grove-landing__nav-link" href="https://github.com/bearlike/Grove/releases">Releases</a>
      <a class="ms-btn ms-btn--ghost grove-landing__github" href="https://github.com/bearlike/Grove"><svg aria-hidden="true" viewBox="0 0 24 24" fill="currentColor"><path d="M12 .3a12 12 0 0 0-3.8 23.4c.6.1.8-.3.8-.6v-2.2c-3.3.7-4-1.4-4-1.4-.5-1.4-1.3-1.8-1.3-1.8-1.1-.8.1-.8.1-.8 1.2.1 1.8 1.2 1.8 1.2 1 1.8 2.8 1.3 3.4 1 .1-.8.4-1.3.8-1.6-2.7-.3-5.5-1.3-5.5-5.9 0-1.3.5-2.4 1.2-3.2-.1-.3-.5-1.5.1-3.2 0 0 1-.3 3.3 1.2a11.5 11.5 0 0 1 6 0c2.3-1.5 3.3-1.2 3.3-1.2.6 1.7.2 2.9.1 3.2.7.8 1.2 1.9 1.2 3.2 0 4.6-2.8 5.6-5.5 5.9.4.4.8 1.1.8 2.2v3.4c0 .3.2.7.8.6A12 12 0 0 0 12 .3z"/></svg><span>GitHub</span></a>
      <a class="ms-btn ms-btn--primary" href="getting-started/">Get started</a>
    </nav>
</header>

<div class="grove-landing dark" data-grove-landing>
  <div class="grove-landing__hero">
    <section class="grove-landing__copy" aria-labelledby="grove-landing-title">
      <h1 id="grove-landing-title">A software factory<br>led by engineers</h1>
      <p>Give coding agents a plan and the files they need. Run tasks in parallel, then review the diffs and test results.</p>
      <ul class="grove-landing__support" aria-label="Works with">
        <li><a href="https://github.com/anthropics/claude-code" aria-label="Claude Code"><img src="logos/agent-displays/claude-code.svg" alt=""></a></li>
        <li><a href="https://github.com/openai/codex" aria-label="Codex"><img src="logos/agent-displays/codex.svg" alt=""></a></li>
        <li><a href="https://opencode.ai" aria-label="OpenCode"><img src="logos/agent-displays/opencode.svg" alt=""></a></li>
        <li><a href="https://linear.app" aria-label="Linear"><img src="logos/support/linear.svg" alt=""></a></li>
        <li><a href="https://github.com" aria-label="GitHub"><img src="logos/support/github.svg" alt=""></a></li>
        <li><a href="https://about.gitea.com/" aria-label="Gitea"><img src="logos/support/gitea.svg" alt=""></a></li>
        <li><a href="https://slack.com" aria-label="Slack"><img src="logos/support/slack.svg" alt=""></a></li>
        <li><a href="https://langfuse.com" aria-label="Langfuse"><img src="logos/support/langfuse.svg" alt=""></a></li>
      </ul>
      <div class="grove-landing__install" id="install" role="group" aria-label="Install Grove">
        <input type="radio" name="grove-install" id="grove-install-uv" value="uv" checked>
        <input type="radio" name="grove-install" id="grove-install-pipx" value="pipx">
        <input type="radio" name="grove-install" id="grove-install-pip" value="pip">
        <div class="grove-landing__install-tabs">
          <label class="grove-landing__install-tab" for="grove-install-uv">uv</label>
          <label class="grove-landing__install-tab" for="grove-install-pipx">pipx</label>
          <label class="grove-landing__install-tab" for="grove-install-pip">pip</label>
          <a class="grove-landing__install-guide" href="getting-started/#install" aria-label="Install guide for macOS, Linux and WSL2">Install guide <span aria-hidden="true">↗</span></a>
          <button type="button" class="grove-landing__copy-command" aria-label="Copy both commands" hidden><svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"><rect x="8" y="8" width="13" height="13" rx="2"/><path d="M15 5V4a1 1 0 0 0-1-1H5a2 2 0 0 0-2 2v9a1 1 0 0 0 1 1h1"/></svg><span role="status">Copy</span></button>
        </div>
        <div class="grove-landing__install-card">
          <pre class="grove-landing__install-panel" data-install="uv"><code><span class="grove-landing__install-tool">uv</span> tool install grove-factory</code>
<code><span class="grove-landing__install-tool">uvx</span> --from grove-factory grove setup</code></pre>
          <pre class="grove-landing__install-panel" data-install="pipx"><code><span class="grove-landing__install-tool">pipx</span> install grove-factory</code>
<code><span class="grove-landing__install-tool">~/.local/bin/grove</span> setup</code></pre>
          <pre class="grove-landing__install-panel" data-install="pip"><code><span class="grove-landing__install-tool">pip</span> install --user grove-factory</code>
<code><span class="grove-landing__install-tool">python3</span> -m grove setup</code></pre>
        </div>
      </div>
      <div class="grove-landing__actions">
        <a class="ms-btn ms-btn--primary" href="home/"><svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 5v15M3 4h5a4 4 0 0 1 4 4 4 4 0 0 1 4-4h5v15h-5a4 4 0 0 0-4 2 4 4 0 0 0-4-2H3z"/></svg>Documentation</a>
        <a class="ms-btn ms-btn--secondary" href="https://github.com/bearlike/Grove"><svg aria-hidden="true" viewBox="0 0 24 24" fill="currentColor"><path d="M12 .3a12 12 0 0 0-3.8 23.4c.6.1.8-.3.8-.6v-2.2c-3.3.7-4-1.4-4-1.4-.5-1.4-1.3-1.8-1.3-1.8-1.1-.8.1-.8.1-.8 1.2.1 1.8 1.2 1.8 1.2 1 1.8 2.8 1.3 3.4 1 .1-.8.4-1.3.8-1.6-2.7-.3-5.5-1.3-5.5-5.9 0-1.3.5-2.4 1.2-3.2-.1-.3-.5-1.5.1-3.2 0 0 1-.3 3.3 1.2a11.5 11.5 0 0 1 6 0c2.3-1.5 3.3-1.2 3.3-1.2.6 1.7.2 2.9.1 3.2.7.8 1.2 1.9 1.2 3.2 0 4.6-2.8 5.6-5.5 5.9.4.4.8 1.1.8 2.2v3.4c0 .3.2.7.8.6A12 12 0 0 0 12 .3z"/></svg>View on GitHub</a>
      </div>
    </section>

    <div class="grove-landing__visual">
      <div class="grove-factory-scene" aria-label="Claude Code, Codex and OpenCode robots travel between two activation coils. Paired electrical links connect to their antennas, then their displays turn into green check marks." role="img">
        <picture>
          <source media="(max-width: 900px)" srcset="img/banners/factory-mobile.webp">
          <img src="img/banners/factory.webp" alt="" fetchpriority="high" decoding="async">
        </picture>
        <canvas class="grove-factory-scene__canvas" data-grove-factory-canvas></canvas>
      </div>
    </div>
  </div>
  <div class="grove-landing__grain" aria-hidden="true"></div>
</div>
<script type="module" src="javascripts/grove-install.js"></script>
<script type="module" src="javascripts/grove-landing.js?v=1"></script>

<div class="grove-overview dark" id="explore-the-docs">
  <section class="grove-band" aria-labelledby="runtimes">
    <div class="grove-wrap grove-runtime">
      <div>
        <h2 id="runtimes">From your laptop<br><span>to the cloud</span></h2>
        <p>Choose your agent harness and model. Give each task its own worktree, container or <a href="runtimes-opensandbox/">remote sandbox</a>.</p>
      </div>
      <a class="grove-launch" href="use-webapp/" aria-label="Explore the web dashboard">
        <img src="img/landing/composer-960.webp"
             srcset="img/landing/composer-640.webp 640w, img/landing/composer-960.webp 960w, img/landing/composer-1600.webp 1600w, img/landing/composer-3328.webp 3328w"
             sizes="auto, (max-width: 720px) 90vw, min(48vw, 760px)" width="960" height="408"
             alt="Grove task composer with project, runtime and agent selectors" loading="lazy" decoding="async" fetchpriority="low">
      </a>
      <div class="grove-columns grove-options">
        <a href="configure-project/"><h3>Team defaults</h3> <p>Keep setup scripts and instructions in your repo</p></a>
        <a href="use-auth/"><h3>Access</h3> <p>Pair a device or sign in with your OIDC provider</p></a>
        <a href="features-runtimes/#resident-and-episodic-platforms"><h3>Elastic runtimes</h3> <p>Scale out on AWS, Azure or Google Cloud and back to zero between turns</p></a>
      </div>
    </div>
  </section>

  <section class="grove-band" aria-labelledby="fleet">
    <div class="grove-wrap">
      <div class="grove-intro">
        <h2 id="fleet">Your fleet<br><span>at a glance</span></h2>
        <p>See which tasks need a decision across servers, VMs and <a href="features-runtimes/">serverless platforms</a>.</p>
      </div>
      <a class="grove-board" href="img/landing/fleet-full.webp" aria-label="Open the full Fleet board screenshot">
        <picture>
          <source media="(max-width: 650px)" srcset="img/landing/fleet-mobile-640.webp 640w, img/landing/fleet-mobile-960.webp 960w, img/landing/fleet-mobile-2400.webp 2400w" sizes="auto, 90vw" width="960" height="686">
          <img src="img/landing/fleet-1440.webp"
               srcset="img/landing/fleet-960.webp 960w, img/landing/fleet-1440.webp 1440w, img/landing/fleet-1920.webp 1920w, img/landing/fleet-4752.webp 4752w"
               sizes="auto, min(90vw, 1440px)" width="1440" height="544"
               alt="Grove workspaces grouped by phase on the Fleet board with branches, progress and requests for input" loading="lazy" decoding="async" fetchpriority="low">
        </picture>
      </a>
      <div class="grove-columns">
        <a href="features-federation/"><h3>Shared compute</h3> <p>Route tasks to machines with the right runtime and room to run</p></a>
        <a href="features-federation/#one-dashboard-for-every-node"><h3>Shared context</h3> <p>Pass findings between Claude Code, Codex and OpenCode across machines</p></a>
        <a href="use-webapp/#steering-the-agent"><h3>Remote review</h3> <p>Approve a plan or change direction from your phone</p></a>
      </div>
    </div>
  </section>

  <section class="grove-band" aria-labelledby="collaboration">
    <div class="grove-wrap">
      <h2 id="collaboration">A review loop<br><span>with the evidence attached</span></h2>
      <div class="grove-columns grove-review">
        <a href="features-inbox/">
          <div class="grove-inbox">
            <picture>
              <source media="(max-width: 720px)" srcset="img/landing/inbox-mobile-552.webp 552w, img/landing/inbox-mobile-1656.webp 1656w" sizes="auto, 90vw" width="552" height="628">
              <img src="img/landing/inbox-1440.webp"
                   srcset="img/landing/inbox-960.webp 960w, img/landing/inbox-1440.webp 1440w, img/landing/inbox-3888.webp 3888w"
                   sizes="auto, (max-width: 960px) 45vw, min(60vw, 960px)" width="1440" height="526"
                   alt="Grove Inbox with unread conversations, labels and attachments" loading="lazy" decoding="async" fetchpriority="low">
            </picture>
          </div>
          <h3>Inbox</h3> <p>Review files and answer questions from every workspace in one place</p>
        </a>
        <a href="features-ticket-providers/">
          <div class="grove-detail">
            <img src="img/landing/tickets-480.webp" srcset="img/landing/tickets-480.webp 480w, img/landing/tickets-1818.webp 1818w"
                 sizes="auto, (max-width: 720px) 28vw, (max-width: 960px) 45vw, min(30vw, 480px)" width="480" height="230"
                 alt="" loading="lazy" decoding="async" fetchpriority="low">
          </div>
          <h3>Linked tickets</h3> <p>Trace each change back to its issue or pull request</p>
        </a>
        <a href="features-attachments/">
          <div class="grove-detail">
            <img src="img/landing/annotation-480.webp"
                 srcset="img/landing/annotation-480.webp 480w, img/landing/annotation-960.webp 960w, img/landing/annotation-1440.webp 1440w, img/landing/annotation-1920.webp 1920w"
                 sizes="auto, (max-width: 720px) 28vw, min(45vw, 720px)" width="480" height="301"
                 alt="" loading="lazy" decoding="async" fetchpriority="low">
          </div>
          <h3>Annotations</h3> <p>Mark the exact change on a screenshot</p>
        </a>
        <a href="features-diagrams/">
          <div class="grove-detail">
            <img src="img/landing/diagram-480.webp" srcset="img/landing/diagram-480.webp 480w, img/landing/diagram-1782.webp 1782w"
                 sizes="auto, (max-width: 720px) 28vw, min(45vw, 720px)" width="480" height="301"
                 alt="" loading="lazy" decoding="async" fetchpriority="low">
          </div>
          <h3>Diagrams</h3> <p>Sketch the plan with your agent in draw.io</p>
        </a>
      </div>
    </div>
  </section>

  <section class="grove-band grove-start" aria-labelledby="start-building">
    <h2 id="start-building">Stay in the loop<br>Not on standby</h2>
    <p>Make your best workflow repeatable and keep the final call on what ships</p>
    <a class="ms-btn ms-btn--primary" href="getting-started/">Get started</a>
  </section>

  <footer class="grove-band">
    <div class="grove-wrap grove-footer">
      <a class="grove-footer__brand" href="." aria-label="Grove home"><img src="img/grove-logo.svg" width="24" height="24" alt=""></a>
      <nav aria-label="Core product"><h3>Core product</h3><a href="use-webapp/">Web app</a><a href="features-runtimes/">Runtimes</a><a href="features-federation/">Federation</a></nav>
      <nav aria-label="Features"><h3>Features</h3><a href="features-inbox/">Inbox</a><a href="features-watches/">Watches</a><a href="features-diagrams/">Diagrams</a></nav>
      <nav aria-label="Resources"><h3>Resources</h3><a href="getting-started/#install">Install</a><a href="home/">Documentation</a></nav>
      <nav aria-label="Connect"><h3>Connect</h3><a href="https://x.com/KrishnaAlagiri">Twitter</a><a href="https://github.com/bearlike/Grove">GitHub</a><a href="https://thekrishna.in/">Krishnakanth Alagiri <span aria-hidden="true">↗</span></a></nav>
    </div>
  </footer>
</div>

import { apiRequest, escapeHtml, fetchAudioBlob, showToast } from "./api.js";
import { getLocalDeepDive, saveDeepDiveLocally, savePodcastLocally } from "./local_storage.js";
import { startVoiceRecognition } from "./voice_commands.js";

const DEEP_DIVE_SUGGESTIONS = [
  "Explain the complete incident",
  "Give me the technical details",
  "Explain the background and history",
  "What are the implications?",
  "Compare different perspectives",
  "What happened before and what happens next?",
  "Explain it for a beginner",
  "Give me an expert-level analysis",
];

function renderMarkdownSimple(md) {
  const lines = String(md || "").split("\n");
  let html = "";
  let inList = false;

  const inlineFormat = (txt) =>
    escapeHtml(txt)
      .replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+|#)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>')
      .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
      .replace(/\*([^*]+)\*/g, "<em>$1</em>");

  for (const raw of lines) {
    const line = raw.trim();
    if (!line) {
      if (inList) {
        html += "</ul>";
        inList = false;
      }
      continue;
    }
    if (line.startsWith("### ")) {
      if (inList) { html += "</ul>"; inList = false; }
      html += `<h3>${inlineFormat(line.slice(4))}</h3>`;
    } else if (line.startsWith("## ")) {
      if (inList) { html += "</ul>"; inList = false; }
      html += `<h2>${inlineFormat(line.slice(3))}</h2>`;
    } else if (line.startsWith("# ")) {
      if (inList) { html += "</ul>"; inList = false; }
      html += `<h1>${inlineFormat(line.slice(2))}</h1>`;
    } else if (line.startsWith("- ") || /^\d+\.\s/.test(line)) {
      if (!inList) {
        html += "<ul>";
        inList = true;
      }
      const itemText = line.startsWith("- ") ? line.slice(2) : line.replace(/^\d+\.\s*/, "");
      html += `<li>${inlineFormat(itemText)}</li>`;
    } else {
      if (inList) { html += "</ul>"; inList = false; }
      html += `<p>${inlineFormat(line)}</p>`;
    }
  }
  if (inList) html += "</ul>";
  return html;
}

export async function renderDeepDiveView(container, ctx, { navigate, playEpisode, voices = [] }) {
  const sessionId = ctx?.sessionId;
  if (sessionId) {
    await renderActiveDeepDive(container, sessionId, { navigate, playEpisode, voices });
    return;
  }

  const prefillTitle = ctx?.title || "";
  const clusterId = ctx?.clusterId || null;
  const podcastId = ctx?.podcastId || null;

  const voiceOpts = voices
    .map((v) => `<option value="${escapeHtml(v.id)}">${escapeHtml(v.name)} (${escapeHtml(v.accent)})</option>`)
    .join("");

  container.innerHTML = `
    <div class="page-header">
      <div>
        <h1>On-Demand Deep Dive Studio</h1>
        <p class="page-subtitle">Transform any news story into a structured investigative article, a dedicated podcast, or both.</p>
      </div>
      <button class="btn btn-secondary btn-sm" id="dd-back-library">View My Deep Dives</button>
    </div>

    <div class="hero-card">
      <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:0.75rem; margin-bottom:1rem;">
        <div>
          <span class="badge badge-teal">Multi-Source Research Pipeline</span>
          <h2 style="margin-top:0.4rem;">${escapeHtml(prefillTitle || "What story or topic would you like to understand deeply?")}</h2>
        </div>
        <button id="dd-voice-btn" class="btn btn-secondary btn-sm">🎙 Speak Request</button>
      </div>

      ${
        !clusterId
          ? `<div class="form-group">
               <label class="form-label">Topic or News Headline</label>
               <input id="dd-title-input" class="input" type="text" value="${escapeHtml(prefillTitle)}" placeholder="e.g., Global semiconductor export controls, or recent ransomware attack..." />
             </div>`
          : ""
      }

      <div class="form-group">
        <label class="form-label">What do you want to understand? (Choose a suggestion or type your own)</label>
        <div class="chip-grid" style="margin-bottom:0.75rem;">
          ${DEEP_DIVE_SUGGESTIONS.map((s) => `<button type="button" class="chip dd-suggest-chip" data-text="${escapeHtml(s)}">${escapeHtml(s)}</button>`).join("")}
        </div>
        <textarea id="dd-query-input" class="textarea" rows="3" placeholder="e.g., Give me a detailed technical breakdown that I can read, OR Explain this entire development in a 10-minute podcast..."></textarea>
      </div>

      <div class="grid-3" style="margin-bottom:1.25rem;">
        <div class="form-group" style="margin-bottom:0;">
          <label class="form-label">Output Format</label>
          <select id="dd-format-select" class="select">
            <option value="">Smart Recommendation (Auto)</option>
            <option value="article">Detailed News Article</option>
            <option value="podcast">Dedicated Deep-Dive Podcast</option>
            <option value="both">Both Article & Podcast</option>
          </select>
        </div>
        <div class="form-group" style="margin-bottom:0;">
          <label class="form-label">Personalised Depth</label>
          <select id="dd-depth-select" class="select">
            <option value="">Auto-detect from request</option>
            <option value="beginner">Beginner (Clear basics & impact)</option>
            <option value="enthusiast">Enthusiast (Technical & analytical)</option>
            <option value="expert">Expert (Risk, architecture & strategy)</option>
          </select>
        </div>
        <div class="form-group" style="margin-bottom:0;">
          <label class="form-label">Podcast Duration (if podcast)</label>
          <select id="dd-duration-select" class="select">
            <option value="3">Short explanation (3 min)</option>
            <option value="5">5-minute deep dive</option>
            <option value="10" selected>10-minute deep dive</option>
            <option value="15">15-minute deep dive</option>
            <option value="custom">Custom minutes...</option>
          </select>
        </div>
      </div>

      <div id="dd-custom-dur-wrap" class="form-group hidden" style="max-width:260px;">
        <label class="form-label">Custom Duration (minutes)</label>
        <input id="dd-custom-dur-input" class="input" type="number" min="2" max="45" value="12" />
      </div>

      ${
        voiceOpts
          ? `<div class="form-group" style="max-width:340px;">
               <label class="form-label">Narration Voice (for podcast)</label>
               <select id="dd-voice-select" class="select">${voiceOpts}</select>
             </div>`
          : ""
      }

      <div style="display:flex; gap:0.75rem; align-items:center; flex-wrap:wrap;">
        <button id="dd-launch-btn" class="btn btn-primary">❖ Launch Deep Dive Research</button>
        <span id="dd-status-msg" style="font-size:0.86rem; color:var(--text-secondary);"></span>
      </div>
    </div>
  `;

  container.querySelector("#dd-back-library")?.addEventListener("click", () => navigate("my-deep-dives"));

  container.querySelectorAll(".dd-suggest-chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      container.querySelectorAll(".dd-suggest-chip").forEach((c) => c.classList.remove("selected"));
      chip.classList.add("selected");
      container.querySelector("#dd-query-input").value = chip.dataset.text;
    });
  });

  container.querySelector("#dd-duration-select")?.addEventListener("change", (e) => {
    container.querySelector("#dd-custom-dur-wrap")?.classList.toggle("hidden", e.target.value !== "custom");
  });

  container.querySelector("#dd-voice-btn")?.addEventListener("click", () => {
    startVoiceRecognition({
      onResult: (txt) => {
        container.querySelector("#dd-query-input").value = txt;
        showToast("Captured voice deep-dive request");
      },
      onError: (msg) => showToast(msg),
    });
  });

  container.querySelector("#dd-launch-btn")?.addEventListener("click", async () => {
    const btn = container.querySelector("#dd-launch-btn");
    const status = container.querySelector("#dd-status-msg");
    const query = container.querySelector("#dd-query-input").value.trim();
    const titleVal = container.querySelector("#dd-title-input")?.value.trim() || prefillTitle;
    const formatVal = container.querySelector("#dd-format-select").value;
    const depthVal = container.querySelector("#dd-depth-select").value;
    const durSel = container.querySelector("#dd-duration-select").value;
    const durationMinutes =
      durSel === "custom"
        ? Number(container.querySelector("#dd-custom-dur-input").value || 10)
        : Number(durSel);
    const voice = container.querySelector("#dd-voice-select")?.value || null;

    if (!clusterId && !titleVal && !query) {
      showToast("Please enter a topic or what you want to explore.");
      return;
    }

    btn.disabled = true;
    status.textContent = "Gathering multi-source articles, building timeline & generating deep dive...";

    try {
      const res = await apiRequest("/api/deep-dives", {
        method: "POST",
        body: JSON.stringify({
          cluster_id: clusterId,
          podcast_id: podcastId,
          title: titleVal,
          query: query || "Explain the complete incident and implications",
          format: formatVal || null,
          depth: depthVal || null,
          duration_minutes: durationMinutes,
          voice,
        }),
      });
      await saveDeepDiveLocally(res.deep_dive);
      navigate("deep-dive", { sessionId: res.deep_dive.id });
    } catch (err) {
      btn.disabled = false;
      status.textContent = "";
      showToast(err.message);
    }
  });
}

async function renderActiveDeepDive(container, sessionId, { navigate, playEpisode, voices }) {
  let dd = null;
  if (navigator.onLine) {
    try {
      const res = await apiRequest(`/api/deep-dives/${sessionId}`);
      dd = res.deep_dive;
      await saveDeepDiveLocally(dd);
    } catch (_) {
      dd = await getLocalDeepDive(sessionId);
    }
  } else {
    dd = await getLocalDeepDive(sessionId);
  }

  if (!dd) {
    container.innerHTML = `<div class="card"><h3>Deep dive not found</h3><button class="btn btn-secondary btn-sm" id="dd-nf-back">Back</button></div>`;
    container.querySelector("#dd-nf-back").onclick = () => navigate("my-deep-dives");
    return;
  }

  const latestArticle = dd.articles?.[dd.articles.length - 1] || null;
  const latestPodcast = dd.podcasts?.[dd.podcasts.length - 1] || null;

  // Poll if linked podcast is still generating
  if (latestPodcast && ["pending", "processing"].includes(latestPodcast.status)) {
    setTimeout(async () => {
      if (document.getElementById("dd-workspace-root")?.dataset.sessionId === String(sessionId)) {
        await renderActiveDeepDive(container, sessionId, { navigate, playEpisode, voices });
      }
    }, 2500);
  } else if (latestPodcast && latestPodcast.status === "completed" && latestPodcast.audio_url) {
    // Ensure deep-dive podcast is cached locally for offline playback
    try {
      const existingBlobCheck = await import("./local_storage.js");
      const localRec = await existingBlobCheck.getLocalPodcast(latestPodcast.id);
      if (!localRec?.offline_available && navigator.onLine) {
        const blob = await fetchAudioBlob(latestPodcast.audio_url);
        await savePodcastLocally(latestPodcast, blob);
      }
    } catch (_) {}
  }

  const timelineHtml = (dd.timeline || [])
    .map((t) => `<li><strong>${escapeHtml(t.date || "Recent")}:</strong> ${escapeHtml(t.event || "")}</li>`)
    .join("");

  const sourcesHtml = (dd.sources || [])
    .map(
      (s) => `
      <div style="padding:0.55rem 0; border-bottom:1px solid var(--border);">
        <div style="font-weight:600; font-size:0.88rem;">${escapeHtml(s.source || "Source")}</div>
        <a href="${escapeHtml(s.original_url || "#")}" target="_blank" rel="noopener" style="font-size:0.86rem;">
          ${escapeHtml(s.headline || s.original_url || "Source link")}
        </a>
      </div>`
    )
    .join("");

  const msgsHtml = (dd.messages || [])
    .map(
      (m) => `
      <div class="chat-msg ${m.role}">
        <div style="font-size:0.74rem; color:var(--text-secondary); margin-bottom:0.2rem;">${m.role === "user" ? "You" : "Newscast Research AI"}</div>
        <div>${renderMarkdownSimple(m.content)}</div>
      </div>`
    )
    .join("");

  container.innerHTML = `
    <div id="dd-workspace-root" data-session-id="${dd.id}">
      <div class="page-header">
        <div>
          <div style="display:flex; gap:0.5rem; margin-bottom:0.45rem; flex-wrap:wrap;">
            <span class="badge badge-accent">Depth: ${escapeHtml(dd.depth_level)}</span>
            <span class="badge badge-teal">${dd.source_count} sources cross-checked</span>
          </div>
          <h1>${escapeHtml(dd.title)}</h1>
          <p class="page-subtitle">Focus: ${escapeHtml(dd.user_query)}</p>
        </div>
        <div style="display:flex; gap:0.55rem; flex-wrap:wrap;">
          ${!latestArticle ? `<button id="dd-gen-article-btn" class="btn btn-secondary btn-sm">Generate Detailed Article</button>` : ""}
          <button id="dd-gen-podcast-btn" class="btn btn-teal btn-sm">
            ${latestPodcast ? "Generate Another Podcast Version" : "Turn into 10-Min Podcast"}
          </button>
          <button id="dd-new-btn" class="btn btn-ghost btn-sm">+ New Deep Dive</button>
        </div>
      </div>

      ${
        latestPodcast
          ? `<div class="hero-card" style="margin-bottom:1.35rem;">
               <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:1rem;">
                 <div>
                   <span class="badge badge-teal">Dedicated Deep-Dive Podcast</span>
                   <h3 style="margin-top:0.35rem;">${escapeHtml(latestPodcast.title)}</h3>
                   <p style="margin:0; color:var(--text-secondary); font-size:0.9rem;">
                     Status: ${escapeHtml(latestPodcast.progress_stage || latestPodcast.status)} (${latestPodcast.progress_percent || 0}%)
                   </p>
                 </div>
                 ${
                   latestPodcast.status === "completed"
                     ? `<button id="dd-play-podcast-btn" class="btn btn-primary">▶ Listen in Synchronised Player</button>`
                     : `<div style="min-width:200px;"><div class="progress-bar"><div class="progress-bar-fill" style="width:${latestPodcast.progress_percent || 20}%"></div></div></div>`
                 }
               </div>
             </div>`
          : ""
      }

      <div class="player-layout">
        <div class="card article-prose">
          ${
            latestArticle
              ? renderMarkdownSimple(latestArticle.content_markdown)
              : `<p style="color:var(--text-secondary);">No written article generated yet for this research session.</p>
                 <button id="dd-inline-gen-article" class="btn btn-primary btn-sm">Generate Detailed Article from Research</button>`
          }
        </div>

        <div style="display:flex; flex-direction:column; gap:1.25rem;">
          <div class="card">
            <h3>Follow-up Exploration</h3>
            <p style="color:var(--text-secondary); font-size:0.85rem; margin-top:0;">Ask follow-up questions using the existing multi-source research context.</p>
            <div id="dd-chat-feed" class="chat-feed">${msgsHtml || '<p style="color:var(--text-secondary);font-size:0.86rem;">Ask anything: e.g., "Can you explain the methodology?" or "Compare regulatory perspectives."</p>'}</div>
            <form id="dd-followup-form" style="display:flex; gap:0.5rem;">
              <input id="dd-followup-input" class="input" type="text" placeholder="Ask a follow-up question..." />
              <button type="submit" class="btn btn-primary btn-sm">Ask</button>
            </form>
          </div>

          <div class="card">
            <h3>Source Comparison & Timeline</h3>
            <p style="color:var(--text-secondary); font-size:0.9rem;">${escapeHtml(dd.source_comparison || "")}</p>
            ${timelineHtml ? `<ul style="color:var(--text-secondary); font-size:0.86rem; padding-left:1.2rem;">${timelineHtml}</ul>` : ""}
          </div>

          <div class="card">
            <h3>Verified Source References (${(dd.sources || []).length})</h3>
            ${sourcesHtml || '<p style="color:var(--text-secondary);">No external links recorded.</p>'}
          </div>
        </div>
      </div>
    </div>
  `;

  container.querySelector("#dd-new-btn")?.addEventListener("click", () => navigate("deep-dive", {}));
  container.querySelector("#dd-play-podcast-btn")?.addEventListener("click", () => playEpisode(latestPodcast));

  const triggerArticle = async () => {
    showToast("Generating structured article...");
    const res = await apiRequest(`/api/deep-dives/${dd.id}/article`, { method: "POST", body: JSON.stringify({}) });
    await saveDeepDiveLocally(res.deep_dive);
    await renderActiveDeepDive(container, sessionId, { navigate, playEpisode, voices });
  };
  container.querySelector("#dd-gen-article-btn")?.addEventListener("click", triggerArticle);
  container.querySelector("#dd-inline-gen-article")?.addEventListener("click", triggerArticle);

  container.querySelector("#dd-gen-podcast-btn")?.addEventListener("click", async () => {
    showToast("Generating 10-minute deep-dive podcast from existing research...");
    const res = await apiRequest(`/api/deep-dives/${dd.id}/podcast`, {
      method: "POST",
      body: JSON.stringify({ duration_minutes: 10 }),
    });
    await saveDeepDiveLocally(res.deep_dive);
    await renderActiveDeepDive(container, sessionId, { navigate, playEpisode, voices });
  });

  container.querySelector("#dd-followup-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const input = container.querySelector("#dd-followup-input");
    const q = input.value.trim();
    if (!q) return;
    input.value = "";
    try {
      await apiRequest(`/api/deep-dives/${dd.id}/ask`, {
        method: "POST",
        body: JSON.stringify({ question: q }),
      });
      await renderActiveDeepDive(container, sessionId, { navigate, playEpisode, voices });
    } catch (err) {
      showToast(err.message);
    }
  });
}


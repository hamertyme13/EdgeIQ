(() => {
  const labels = { pending: "Waiting for results", ready: "Ready for next pick", lost: "Streak ended",
    complete: "Target reached", cashed_out: "Cash-out recorded" };

  function setup({ api, escapeHtml, draft }) {
    const panel = document.getElementById("entry-streaks");
    if (!panel) return;
    const status = document.getElementById("streak-status");
    const autoStatus = document.getElementById("streak-auto-status");
    const list = document.getElementById("streak-list");
    const mode = document.getElementById("streak-mode");
    const wager = document.getElementById("streak-wager");
    const wagerField = document.getElementById("streak-wager-field");
    const start = document.getElementById("streak-start");
    const openingDate = document.getElementById("streak-date");
    const confirmWins = document.getElementById("streak-confirm");
    const submit = document.getElementById("streak-submit");
    const refresh = document.getElementById("streak-refresh");
    let busy = false;

    function render({ streaks, automatic_paper_provider = "Underdog" }) {
      const activeSlots = new Set(streaks.filter((row) => row.slot && ["ready", "pending"].includes(row.status))
        .map((row) => row.slot)).size;
      autoStatus.textContent = `Automatic paper streaks: ${activeSlots} of 2 active · ${automatic_paper_provider} feed.${activeSlots < 2
        ? " Open slots wait for eligible offers." : ""}`;
      list.innerHTML = streaks.map((streak) => {
        const path = encodeURIComponent(streak.id);
        const title = streak.slot ? `Auto Paper ${Number(streak.slot)}` : streak.mode === "paper" ? "Paper Streak" : "Underdog Tracker";
        const legs = streak.legs.map((leg, index) =>
          `<li><strong>${escapeHtml(leg.player)}</strong> · ${escapeHtml(leg.direction)} ${escapeHtml(leg.line)} ${escapeHtml(leg.stat)} · ${escapeHtml(leg.result)}
            ${leg.day ? `<small class="subtle"> · ${escapeHtml(leg.day)}</small>` : ""}
            ${streak.slot && leg.platform ? `<small class="subtle"> · ${escapeHtml(leg.platform)}</small>` : ""}
            ${leg.actual == null ? "" : ` · Final ${escapeHtml(leg.actual)} (${escapeHtml(leg.source)})`}
            ${!streak.slot && leg.result === "Pending" && ["pending", "lost"].includes(streak.status)
              ? `<form data-streak-action="${path}/result" class="button-row">
                  <input type="hidden" name="index" value="${index}">
                  <select name="result" aria-label="Pick result" required>
                    <option value="" disabled selected>Select result</option><option>Win</option><option>Loss</option><option value="Push">Push / Void</option>
                  </select>
                  <button type="submit" class="secondary">Record Result</button></form>` : ""}
          </li>`).join("");
        return `<article class="suggestion">
          <div class="suggestion-top"><strong>${title}</strong><span class="status-pill">${escapeHtml(labels[streak.status] || streak.status)}</span></div>
          <p>${Number(streak.hits)} of ${Number(streak.target)} hits${streak.cash_out_amount == null ? "" : ` · Cash-out ${escapeHtml(streak.cash_out_amount)} USD`}</p>
          <progress aria-label="${title} progress" value="${Number(streak.hits)}" max="${Number(streak.target)}"></progress>
          <ol>${legs}</ol>
          ${streak.status === "ready" && !streak.can_advance ? `<p class="subtle">${streak.slot ? "Waiting for eligible offers or the next Eastern date." : "Next pick unlocks on the next Eastern date."}</p>` : ""}
          ${streak.can_advance ? `<form data-streak-action="${path}/advance"><button class="secondary" type="submit">Add ${Number(streak.next_pick_count)} From Draft</button></form>` : ""}
          ${streak.can_cash_out ? `<form data-streak-action="${path}/cash-out" class="form-grid">
            <label class="field-label">Received from Underdog (USD)<input name="amount" type="number" min="0.01" step="0.01" required></label>
            <button class="secondary" type="submit">Record Cash-Out</button></form>` : ""}
        </article>`;
      }).join("") || '<p class="subtle">No streaks yet.</p>';
    }

    async function run(action, working = "Loading streaks…") {
      if (busy) return;
      busy = true;
      panel.setAttribute("aria-busy", "true");
      status.textContent = working;
      try {
        if (action) {
          await action();
          status.textContent = "Streak saved.";
        }
        try {
          render(await api("/api/streaks"));
          if (!action) status.textContent = "";
        } catch (error) {
          if (!action) throw error;
          status.textContent = "Streak saved. Refresh to see the update.";
        }
      } catch (error) {
        status.textContent = error.message || "Could not update streaks. Try again.";
      } finally {
        busy = false;
        panel.removeAttribute("aria-busy");
      }
    }

    function picks(importing = false) {
      const props = draft();
      if (!props.length || props.some(({ platform }) => platform !== "Underdog")) {
        throw new Error("Set Entry Builder to Underdog and add picks to the draft first.");
      }
      if (importing && (props.length < 2 || props.length > 3)) {
        throw new Error("Add both opening wins to the draft, followed by today's pick if you already added one in Underdog.");
      }
      if (!importing && props.length > 2) throw new Error("A streak takes two opening picks and one pick after that.");
      return props;
    }

    const post = (path, payload) => api(`/api/streaks${path}`, { method: "POST", body: JSON.stringify(payload) });
    const syncMode = () => {
      const importing = mode.value === "import";
      wagerField.hidden = mode.value === "paper";
      wager.required = !wagerField.hidden;
      for (const id of ["streak-date-field", "streak-confirm-field", "streak-import-order"]) {
        document.getElementById(id).hidden = !importing;
      }
      openingDate.required = importing;
      confirmWins.required = importing;
      submit.textContent = importing ? "Import Draft Streak" : "Start With Draft Picks";
    };
    mode.addEventListener("change", syncMode);
    syncMode();
    start.addEventListener("submit", (event) => {
      event.preventDefault();
      const importing = mode.value === "import";
      run(() => importing ? post("/import", {
        opening_day: openingDate.value, confirmed_opening_wins: confirmWins.checked,
        wager: Number(wager.value), props: picks(true),
      }) : post("", {
        mode: mode.value, wager: mode.value === "tracked" ? Number(wager.value) : null, props: picks(),
      }), importing ? "Importing streak…" : "Starting streak…");
    });
    list.addEventListener("submit", (event) => {
      const action = event.target.dataset.streakAction;
      if (!action) return;
      event.preventDefault();
      const fields = new FormData(event.target);
      run(() => {
        const payload = action.endsWith("/advance") ? { props: picks() } : action.endsWith("/cash-out")
          ? { amount: Number(fields.get("amount")) } : { index: Number(fields.get("index")), result: fields.get("result") };
        return post(`/${action}`, payload);
      }, "Saving streak…");
    });
    panel.addEventListener("toggle", () => { if (panel.open) run(); });
    refresh.addEventListener("click", () => run());
  }

  window.EdgeIQStreaks = { setup };
})();

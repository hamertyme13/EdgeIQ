(() => {
  const finite = (value) => typeof value === "number" && Number.isFinite(value);

  function payoutComparison(data) {
    const model = data.model_payout_analysis || {};
    const platformValue = data.platform_value || {};
    const samePlatform = Boolean(data.entry?.platform && platformValue.authoritative_platform === data.entry.platform);
    const entered = model.source === "user_entered_payout" && finite(model.displayed_multiplier) && model.displayed_multiplier > 1;
    const confirmed = platformValue.payout_verified === true && samePlatform && Boolean(platformValue.authoritative_economics);
    const payout = entered ? model : confirmed ? platformValue.authoritative_economics : null;
    const isFlex = model.payout_type === "flex";
    const multiplier = model.break_even_all_hit_multiplier;
    return {
      payout, entered,
      payoutLabel: entered ? "User-entered terms" : confirmed ? "Confirmed for this sportsbook" : "Unverified payout",
      breakEven: isFlex ? "Depends on the payout table" : finite(multiplier) && multiplier > 0 ? `${multiplier.toFixed(2)}×` : "Unavailable",
      breakEvenNote: isFlex ? "Flex cards can pay on partial hits. Enter the full payout table to estimate expected value."
        : "Assumes the card pays only when all legs hit, with no refunds or reduced cards. Includes your stake; not a sportsbook quote.",
    };
  }

  function render(data, escape) {
    const props = data.entry?.props || [];
    const model = data.model_payout_analysis || {};
    const percent = (value) => finite(value) ? `${value.toFixed(1)}%` : "Unavailable";
    const adjusted = model.all_hit_probability, independent = model.independent_all_hit_probability;
    const delta = finite(adjusted) && finite(independent) ? `${(adjusted - independent).toFixed(1)} percentage points` : "Unavailable";
    const { payout, entered, payoutLabel, breakEven, breakEvenNote } = payoutComparison(data);
    const exposure = [["Player", "player"], ["Team", "team"], ["Game", "game"], ["Stat", "stat"], ["Direction", "direction"]].map(([label, key]) => {
      const counts = new Map();
      props.forEach((prop) => { const value = String(prop[key] || "Unknown"); counts.set(value, (counts.get(value) || 0) + 1); });
      return [...counts].filter(([value, count]) => count > 1 && value !== "Unknown")
        .map(([value, count]) => `${label} ${escape(value)} appears on ${count} legs.`).join(" ");
    }).filter(Boolean).join(" ");
    const pairs = [];
    props.forEach((left, i) => props.slice(i + 1).forEach((right, offset) => {
      const value = model.correlation_matrix?.[i]?.[i + offset + 1];
      if (finite(value) && value !== 0) pairs.push({ value, label: `${left.player} ${left.stat} / ${right.player} ${right.stat}` });
    }));
    const positive = pairs.filter(p => p.value > 0).sort((a, b) => b.value - a.value)[0];
    const negative = pairs.filter(p => p.value < 0).sort((a, b) => a.value - b.value)[0];
    const pairLabel = (pair) => pair ? `${escape(pair.label)} (${pair.value.toFixed(2)})` : "None reported";
    const checked = (data.evidence_validation?.legs || []).filter(leg => leg.parlayapi_check === "matched").length;
    return `<section class="consumer-entry-summary"><h3>Entry summary</h3>
      <p>${escape(data.entry?.platform || "Platform unavailable")} · ${props.length} legs · ${escape(data.risk?.level || "Unknown")} risk</p>
      ${checked ? `<p class="subtle">ParlayAPI checked the line type and allowed sides for ${checked} of ${props.length} picks. It does not verify payouts.</p>` : ""}
      <dl><div><dt>Complete-card probability (correlation adjusted)</dt><dd>${percent(adjusted)}</dd></div>
      <div><dt>Independent probability</dt><dd>${percent(independent)}</dd></div>
      <div><dt>Correlation difference</dt><dd>${delta}</dd></div>
      <div><dt>Break-even payout</dt><dd>${breakEven}</dd></div>
      <div><dt>Card payout</dt><dd>${finite(payout?.displayed_multiplier) && payout.displayed_multiplier > 0 ? `${payout.displayed_multiplier}× · ${payoutLabel}` : payoutLabel}</dd></div>
      <div><dt>Estimated card EV</dt><dd>${payout ? percent(payout.expected_value) : "Unverified payout"}</dd></div></dl>
      <p class="subtle">A better line on one pick does not establish card value. ${entered ? "This estimate uses the payout you entered, not a verified sportsbook quote." : payout ? "This estimate uses the confirmed card payout." : "Enter the exact payout for this card to estimate its value."}</p>
      <p class="subtle">${breakEvenNote}</p>
      <p class="subtle">All-leg win probability is not profit probability. These are estimates, not guaranteed outcomes.</p>
      <details><summary>How the picks affect each other</summary>
      <p>${positive ? `The picks most likely to move together are ${pairLabel(positive)}. If one misses, the other may be more likely to miss too.` : "The model found no positive link between picks. That does not mean the picks are independent."}
      ${negative ? `The picks most likely to work against each other are ${pairLabel(negative)}.` : ""}</p>
      <p>${exposure || "No repeated details were found among the known picks."} Repeating a player or game can put more of the card at risk from a single event.</p></details></section>`;
  }
  window.EdgeIQEntrySummary = { render, payoutComparison };
})();

(() => {
  const escape = value => String(value ?? "").replace(/[&<>"']/g, char => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[char]));
  const metric = (label, value) => `<div><dt>${escape(label)}</dt><dd>${escape(value)}</dd></div>`;
  const percent = value => value != null && value !== "" && Number.isFinite(Number(value))
    ? `${Number(value).toFixed(0)}%` : "Unavailable";
  const quantity = value => value != null && value !== "" && Number.isFinite(Number(value))
    ? Number(value).toFixed(1).replace(/\.0$/, "") : "Unavailable";

  function validProbability(value) {
    if (typeof value !== "number" && (typeof value !== "string" || !value.trim())) return null;
    const number = Number(value);
    return Number.isFinite(number) && number >= 0 && number <= 100 ? number : null;
  }

  function calibratedProbability(prop) {
    const calibration = prop.calibration_presentation || {};
    return calibration.status === "CALIBRATED" && Number(calibration.sample_size) > 0
      ? validProbability(calibration.calibrated_probability) : null;
  }

  function primaryConfidence(prop) {
    return calibratedProbability(prop) ?? validProbability(prop.confidence);
  }

  function render(prop, options = {}) {
    const index = Number(prop._sourceIndex);
    const calibration = prop.calibration_presentation || {};
    const receipt = prop.decision_receipt || {};
    const eligibility = prop.recommendation_eligibility || {};
    const score = prop.edgeiq_score || {};
    const expired = prop.recommendation_freshness?.status === "expired"
      || (prop.edgeiq_score_freshness && prop.edgeiq_score_freshness.status !== "fresh");
    const actionable = prop.actionable ?? Boolean(
      prop.market_supported !== false && Number(prop.trust?.score || 0) >= 50
      && Number(prop.confidence || 0) >= 52
    );
    const hasCalibration = calibratedProbability(prop) !== null;
    const hasRawModel = calibration.model_probability != null && calibration.model_probability !== ""
      && Number.isFinite(Number(calibration.model_probability));
    const hasProvisional = ["PARTIAL", "DEGRADED"].includes(calibration.status)
      && calibration.calibrated_probability != null && calibration.calibrated_probability !== ""
      && Number.isFinite(Number(calibration.calibrated_probability));
    const modelProbability = hasRawModel ? calibration.model_probability : prop.confidence;
    const market = receipt.market_probability == null
      ? "No exact-line odds" : `${Number(receipt.market_book_count || 0)} book${Number(receipt.market_book_count || 0) === 1 ? "" : "s"} · ${percent(receipt.market_probability)}`;
    const freshness = expired ? "Expired · refresh" : prop.recommendation_freshness?.status === "fresh"
      ? "Fresh" : "Unverified";
    const offerType = prop.adjusted_line
      ? prop.is_discounted_line ? "Discounted line" : String(prop.line_offer_type || "").toLowerCase() === "demon" ? "Demon · Over only" : "Adjusted payout"
      : "Standard line";
    const status = prop._readyReason || (expired ? prop.edgeiq_score_freshness?.label || "Expired · refresh required"
      : eligibility.label || (!actionable ? "Research only · cannot add" : "Fresh recommendation"));
    const statusTone = prop._readyLane
      ? {ready: "success-text", paper: "warning-text", review: "danger-text"}[prop._readyLane]
      : eligibility.paid_ready ? "success-text" : expired || !actionable ? "danger-text" : "warning-text";
    const highCalibrated = hasCalibration && Number(calibration.calibrated_probability) >= 90;
    const high = !expired && (highCalibrated || Number(score.score) >= 90);
    const confidence = primaryConfidence(prop);
    const primaryProbability = confidence === null ? "Unavailable" : `${quantity(confidence)}%`;
    const primaryLabel = hasCalibration ? "Calibrated probability"
      : hasProvisional ? "Provisional probability"
        : calibration.status === "INSUFFICIENT_SAMPLE" ? "Capped model probability" : "Model probability";
    const fragility = prop.counterargument?.fragility_label || "Unavailable";
    const marketProbability = receipt.market_probability == null ? null : Number(receipt.market_probability);
    const edgeValue = hasCalibration ? calibration.calibrated_probability : prop.confidence;
    const edgeProbability = edgeValue == null || edgeValue === "" ? null : Number(edgeValue);
    const comparison = Number.isFinite(marketProbability) && Number.isFinite(edgeProbability)
      ? `<div class="recommendation-probability-compare" aria-label="Market ${percent(marketProbability)}, EdgeIQ ${percent(edgeProbability)}">
          <span>Market ${percent(marketProbability)}</span><span>EdgeIQ ${percent(edgeProbability)}</span>
          <div class="recommendation-probability-track"><i style="left:${Math.max(0, Math.min(100, marketProbability))}%" title="Market probability"></i><b style="left:${Math.max(0, Math.min(100, edgeProbability))}%" title="EdgeIQ probability"></b></div>
        </div>` : "";
    const discounted = prop.discounted_option;
    const discountedProbability = discounted?.probability == null ? "Estimate unavailable" : `${percent(discounted.probability)} model estimate`;
    return `<article class="opportunity-row recommendation-card ${expired ? "opportunity-expired" : ""} ${high ? "high-confidence-card" : ""}" data-risk-lane="${escape(prop.risk_profile?.key || "aggressive")}">
      ${high ? `<span class="high-confidence-banner">${highCalibrated ? "High calibrated confidence" : "High EdgeIQ score"}</span>` : ""}
      <div class="recommendation-card-heading">
        <label aria-label="Select ${escape(prop.player || `opportunity ${index + 1}`)}"><input class="opportunity-select" type="checkbox" data-select-opportunity="${index}" ${expired || !actionable ? "disabled" : ""} /></label>
        <div class="recommendation-card-identity"><strong>${escape(prop.player || "Player unavailable")}</strong><span>${escape(prop.stat || "Stat unavailable")} · <b>${escape(prop.direction || "Over")} ${quantity(prop.line)}</b></span><small>${escape(prop.platform || options.platform || "Provider")} · ${escape(prop.sport || options.sport || "Sport unavailable")} · ${escape(offerType)}</small></div>
        <div class="recommendation-card-score"><strong>${score.score == null ? "-" : quantity(score.score)}</strong><small>EdgeIQ Score · ${escape(score.label || "Unrated")}</small></div>
      </div>
      <dl class="recommendation-card-metrics">
        ${metric(primaryLabel, primaryProbability)}
        ${metric("Grade", score.label || "Unrated")}
        ${metric("Fragility", fragility)}
        ${metric("Evidence", freshness)}
      </dl>
      ${comparison}
      <p class="recommendation-card-context">Model ${percent(modelProbability)}${hasProvisional ? ` · Provisional adjustment ${percent(prop.confidence)}` : ""} · Projection ${quantity(receipt.projection ?? prop.projection)} · ${escape(market)}${!hasCalibration && calibration.label ? ` · ${escape(calibration.label)}` : ""}</p>
      ${discounted ? `<p class="recommendation-card-context"><span class="status-pill" title="PrizePicks discounted line; payout may be lower than the standard line">PrizePicks discounted</span> ${escape(discounted.direction)} ${quantity(discounted.line)} · ${discountedProbability}. Alternate only; lower payout may offset the higher hit chance. Not used in EdgeIQ Score.</p>` : ""}
      <p class="recommendation-card-status ${statusTone}">${escape(status)}</p>
      <div class="opportunity-actions recommendation-card-actions">
        <button class="secondary" type="button" data-add-opportunity="${index}" ${expired || !actionable ? "disabled" : ""}>Add to Entry</button>
        ${discounted ? `<button class="secondary" type="button" data-add-discounted-opportunity="${index}" ${expired || !actionable ? "disabled" : ""} title="Load the discounted PrizePicks offer as a paper entry for fresh analysis">Use discounted</button>` : ""}
        <button class="secondary" type="button" data-inspect-opportunity="${index}">Proof</button>
        <button class="secondary" type="button" data-challenge-opportunity="${index}" title="Review recorded reasons this recommendation could fail">Challenge</button>
        <button class="secondary" type="button" data-timeline-opportunity="${index}">Timeline</button>
        <button class="secondary" type="button" data-compare-opportunity="${index}" aria-pressed="false">Compare</button>
      </div>
      ${window.EdgeIQRecommendationDisclosure?.render(prop) || ""}
    </article>`;
  }
  window.EdgeIQRecommendationCard = {render, primaryConfidence};
})();

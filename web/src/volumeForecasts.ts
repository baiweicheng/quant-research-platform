export const volumeModelStart = "2019-01-02";

export function volumeForecast(id?: string) {
  if (id === "volume_spike_index" || id === "volume_spike_index_quarterly") {
    return {
      quarterly: id.endsWith("_quarterly"),
      label: "Spike avoidance score",
      meaning:
        "Higher scores favor smaller predicted spikes in daily dollar volume relative to the monthly median.",
      modelNote: "A quadratic ridge model ranks next month’s activity.",
    };
  }
  if (id === "trading_depth_index" || id === "trading_depth_index_quarterly") {
    return {
      quarterly: id.endsWith("_quarterly"),
      label: "Trading depth score",
      meaning:
        "Higher scores favor greater predicted median daily dollar volume.",
      modelNote: "A quadratic ridge model ranks next month’s activity.",
    };
  }
  if (id === "extra_trees_volume_spike_index") {
    return {
      quarterly: true,
      label: "Extra-Trees spike score",
      meaning:
        "Higher scores favor smaller predicted spikes in daily dollar volume relative to the monthly median.",
      modelNote:
        "An 80-tree Extra-Trees ensemble uses 44 price, OHLC, liquidity, network, and macro features.",
    };
  }
  if (id === "pinball_gbdt_tail_index") {
    return {
      quarterly: true,
      label: "Quantile downside score",
      meaning:
        "Higher scores favor milder predicted 1-in-10 (10th-percentile) next-month underperformance versus SPY.",
      modelNote:
        "A 45-tree quantile gradient-boosted model optimizes smooth pinball loss (tau = 0.10) on 44 price, OHLC, liquidity, network, and macro features.",
    };
  }
}

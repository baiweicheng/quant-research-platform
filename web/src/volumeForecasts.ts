export const volumeModelStart = "2019-01-02";

export function volumeForecast(id?: string) {
  if (id === "volume_spike_index") {
    return {
      label: "Spike avoidance score",
      meaning:
        "Higher scores favor smaller predicted spikes in daily dollar volume relative to the monthly median.",
    };
  }
  if (id === "trading_depth_index") {
    return {
      label: "Trading depth score",
      meaning:
        "Higher scores favor greater predicted median daily dollar volume.",
    };
  }
}

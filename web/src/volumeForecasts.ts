export const volumeModelStart = "2019-01-02";

export function volumeForecast(id?: string) {
  if (id === "volume_spike_index" || id === "volume_spike_index_quarterly") {
    return {
      quarterly: id.endsWith("_quarterly"),
      label: "Spike avoidance score",
      meaning:
        "Higher scores favor smaller predicted spikes in daily dollar volume relative to the monthly median.",
    };
  }
  if (id === "trading_depth_index" || id === "trading_depth_index_quarterly") {
    return {
      quarterly: id.endsWith("_quarterly"),
      label: "Trading depth score",
      meaning:
        "Higher scores favor greater predicted median daily dollar volume.",
    };
  }
}

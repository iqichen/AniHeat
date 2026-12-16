/** Keep the track at its final size, even when motion is disabled. */
export function MeterFill({ value, max = 1 }: { value: number | null; max?: number }) {
  const ratio = value != null && Number.isFinite(value) && Number.isFinite(max) && max > 0
    ? Math.max(0, Math.min(1, value / max)) : 0
  return <i className="meter-fill" style={{ transform: "scaleX(" + ratio + ")" }} />
}

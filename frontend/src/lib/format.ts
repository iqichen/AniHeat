type Value = number | null | undefined
const valid = (n: Value): n is number => n != null && Number.isFinite(n)
const decimal = new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 2 })
const compact = new Intl.NumberFormat("zh-CN", { notation: "compact", maximumFractionDigits: 1 })

const integer = new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 0 })

export const formatNumber = (n: Value) => valid(n) ? decimal.format(n) : "—"
export const formatHeat = (n: Value) => valid(n) ? compact.format(n) : "—"
export const formatHeatScore = (n: Value) => valid(n) ? integer.format(Math.round(n * 1000)) : "—"
export const formatPercent = (n: Value) => valid(n) ? (100 * n).toFixed(1) + "%" : "—"
export const formatRankDelta = (n: Value) => !valid(n) ? "—" : n === 0 ? "持平" :
  (n > 0 ? "↑ " : "↓ ") + Math.abs(n)

const seasons: Record<string, string> = { "01": "1月", "04": "4月", "07": "7月", "10": "10月" }
export function formatSeason(key: string) {
  const [year, month] = key.split("-")
  return seasons[month] ? year + "年" + seasons[month] : key || "—"
}

type Title = Partial<Record<"nameCn" | "nameJp" | "titleRaw" | "charRaw" | "title" | "name", string | null>>
export function formatTitle(row: Title) {
  return [row.charRaw, row.nameCn, row.titleRaw, row.title, row.name, row.nameJp]
    .find(value => value?.trim())?.trim() || "未命名"
}

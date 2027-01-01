export type Kind = "anime" | "male" | "female"
type Num = number | null
type Named = { nameCn: string | null; nameJp: string | null }
type Cover = { coverUrl?: string | null }
type Subject = Named & Cover & { animeId: number; bgmId: Num; season: string | null; bgmScore: Num }
export type CurveStatus = "pending" | "announced" | "completed"
export type ForecastState = "ready" | "airing_no_end_date" | "missing_metadata" | "prior_only"
  | "computing" | "announced" | "completed" | "unavailable"
type PredictionSource = "model" | "prior_only" | "observed" | null
type ForecastContext = {
  forecastState: ForecastState; predictionSource: PredictionSource; airingStatus: string | null
}
type Forecast = {
  generationId?: string | null; predictionSource?: PredictionSource
  pTotal: Num; pRemain: Num; pNext30: Num; pNext90: Num
  announced: boolean; status: CurveStatus | null
}
export type ForecastSummary = Forecast & {
  announceDate: string | null
}
export type Snapshot = ForecastSummary & {
  animeId: number; bgmId: Num; ipId: string | null; asOf: string; modelVersion: string
}
export type CurveRow = Named & Cover & Snapshot & {
  studio: string | null; startDate: string | null; endDate: string | null
  season?: string | null; rank?: Num; score?: Num; seasonPct?: Num
}
export type TopVideo = {
  runId: number; entityType: "anime" | "char_m" | "char_f"; entityId: number | string
  position: number; bvid: string; title: string; author: string; mid: number
  play: number; pubdate: number; contribution: number; contribPct: number
}
type Ranked = {
  animeId: Num; bgmId: Num; ipId: string | null; nameCn: string | null; coverUrl: string | null
  rank: number; rankDelta: Num; score: Num; scoreChangePct: Num; seasonPct: Num
  historyPct: Num; videoCount: Num; upCount: Num; topVideos: TopVideo[]; flags: string[]
}
export type StageAnime = Ranked & ForecastContext & {
  titleRaw: string; banLabel: string; curve: ForecastSummary | null
}
export type StageCharacter = Ranked & { charId: Num; charRaw: string; animeRaw: string; gender: string }
export type Stage = {
  period: Period; hasWeekly: boolean
  season: string; seasons: string[]; boardId: number; capturedAt: string; indexedAt: string
  asOf: string | null; modelVersion: string | null; sourceNote: string
  counts: Record<Kind, number>
  top15: { anime: StageAnime[]; male: StageCharacter[]; female: StageCharacter[] }
}
type BoardForecast = Omit<ForecastSummary, "announced"> & { announced: boolean | null }
export type BoardRow = Omit<StageAnime, "curve" | keyof ForecastContext> & BoardForecast
export type CharRow = StageCharacter & BoardForecast & { gender: "M" | "F"; banLabel: string }
export type Season = { boardId: number; season: string; capturedAt: string; indexedAt: string; animeCount: number; maleCount: number; femaleCount: number }
export type Seasons = { seasons: Season[]; currentSeason: string; openSeasons: string[] }
export type Board = Omit<Season, "capturedAt" | "indexedAt"> & {
  capturedAt?: string | null; indexedAt?: string | null
  algorithmVersion?: string | null
  curveAsOf: string | null; curveModelVersion: string | null
} & ({ boardType: "anime"; rows: BoardRow[] } | { boardType: "male" | "female"; rows: CharRow[] })
export type ModelMetrics = {
  auc?: Num; brier?: Num; logloss?: Num; ece10?: Num
  ece?: Num; brier30?: Num; brier90?: Num; jointLogloss?: Num
  top15Precision?: Num; top15Hits?: Num; top15Slots?: Num
  nTrain?: Num; nQueries?: Num; nOof?: Num; pos?: Num; nFeat?: Num; score?: Num
  time23Auc?: Num; time23Logloss?: Num; time23Ece10?: Num
  recent25Auc?: Num; recent25Ece10?: Num
}
export type ModelHighlights = {
  top50Precision?: Num; top50Hits?: Num; top50Lift?: Num
  top100Precision?: Num; top100Hits?: Num; top100Lift?: Num
  highConfThreshold?: Num; highConfHitRate?: Num; highConfHits?: Num; highConfN?: Num
  lowConfThreshold?: Num; lowConfRejectRate?: Num; lowConfCorrect?: Num; lowConfN?: Num
}
export type ModelSurvival = {
  kind?: string; u0?: Num; lateShare?: Num; lateMeanDays?: Num; n?: Num; trainedAt?: string | null
}
export type Model = {
  name: string; file: string; version?: string; arch?: string; features?: number
  auc?: Num; auc2y?: Num; dateErrDays?: Num; trainedAt?: string | null
  metrics?: ModelMetrics; highlights?: ModelHighlights; ensemble?: string[]; survival?: ModelSurvival
}
export type Predictions = { items: CurveRow[]; model: Model; asOf: string | null; total?: number }
export type RecordRow = Partial<Omit<CurveRow, "announced"> & Ranked> & { announced?: boolean | null } & {
  bestRank?: number; bestSeason?: string; bestScore?: number; gender?: string; appearances?: number
  titleRaw?: string; title?: string; charRaw?: string; charId?: Num; charName?: string; animeRaw?: string; name?: string
}
export type Anchors = { todayDay: Num; endDay: Num; announceDay: Num; startDate: string | null }
export type Points = { day: number[]; p: number[] }
export type Series = Points & Anchors
export type CurveDetail = Anchors & {
  announceDate?: string | null
  generationId: string; predictionSource: PredictionSource; asOf: string; modelVersion: string
  status: "ok"; series: Points; bgmId: number; announced: boolean; completed: boolean
  pStart: Num; pTotal: Num; pRemain: Num; today: string
}
export type Detail = ForecastContext & {
  anime: Subject & {
    ipId: string | null; ipOrder: Num; malId: Num; nameEn: string | null; type: string | null
    startDate: string | null; endDate: string | null; studio: string | null; tags: string[] | null; episodes: Num
    heatDate?: string | null; heatSeason?: string | null
    heatBasis?: "bili_discussion" | "yuc_quarter" | "yuc_stream" | "yuc_movie" | null
    heatSource?: string | null
    bgmVotes: Num; malScore: Num; malMembers: Num; sourceType: string | null
    bgmWish?: Num; bgmDoing?: Num; bgmCollect?: Num; bgmOnHold?: Num; bgmDropped?: Num
    anilistPopularity: Num; anilistFavourites: Num; director: string | null
    broadcastSlot: string | null; broadcastDay: Num; airingStatus: string | null
    pixivIllusts?: Num; biliHeat?: Num
  }
  producers?: { name: string; role: string | null }[]
  sourceWork?: {
    title: string | null; sourceType: string | null; status: string | null
    volumes: Num; chapters: Num; adaptedVolume: number | string | null
  } | null
  ip: Named & { ipId: string; aliases: string[]; sourceType: string | null; pixivIllusts: Num; biliHeat: Num } | null
  characters: (Named & Cover & { charId: number; gender: string; role: string | null })[]
  boardEntry: { period: Period; season: string; capturedAt: string; rank: number; score: Num; flags: string[] } | null
  heatHistory: RecordRow[]; ipHistory: RecordRow[]; characterRanks: RecordRow[]; peers: RecordRow[]
  topVideos: TopVideo[]; curve: Snapshot | null; series: Series | null
}
export type Search = {
  anime: (Omit<Subject, "bgmScore"> & { nameEn: string | null; ipId: string | null; heatSeason?: string | null })[]
  ips: (Named & { ipId: string })[]
  characters: (Named & Cover & { charId: number; ipId: string | null; gender: string })[]
}

export type Period = "seasonal" | "weekly"

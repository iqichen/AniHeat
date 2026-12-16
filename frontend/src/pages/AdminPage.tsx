import { useEffect, useState } from "react"
import { useAdminAction, useHealth, useJobs, useSession, unauthorized, type AdminSession } from "../api/admin"
import { useSeasons } from "../api/heat"
import type { Job, Period } from "../api/types"
import { formatSeason } from "../lib/format"
import { useAura } from "../features/stage/AuraBackdrop"
import "../styles/admin.css"

const states: Record<string, string> = {
  running: "运行中", queued: "排队中", done: "已完成", failed: "失败", cancelled: "已取消"
}

const stages: Record<string, string> = {
  board: "生成榜单", screen: "初筛", deep: "深度采集", alias_sync: "同步别名"
}

const key = "aniheat.admin"
function readToken() {
  try { return sessionStorage.getItem(key) } catch { return null }
}
function storeToken(token?: string) {
  try {
    if (token) sessionStorage.setItem(key, token)
    else sessionStorage.removeItem(key)
  } catch { /* Storage disabled: keep this session in memory only. */ }
}
let nextId = 0
const login = (token: string) => ({ token, id: ++nextId })

function JobRow({ job, cancel, busy }: { job: Job; cancel?: () => void; busy?: boolean }) {
  return <div className="admin-job">
    <div>
      <strong>{formatSeason(job.season)} · {job.kind === "alias_sync" ? "别名同步" : job.periodType === "weekly" ? "周榜" : "季榜"}</strong>
      <small data-state={job.status}>{states[job.status] || job.status}
        {job.status === "running" && " · " + (stages[job.stage] ?? job.stage) + " " + job.progress + "%"}
        {job.message && " · " + job.message}
      </small>
      {job.status === "running" && <progress aria-label="任务进度" value={job.progress} max={100} />}
      <small>{(job.finishedAt || job.createdAt).replace("T", " ").slice(0, 19)} · {job.jobId}</small>
    </div>
    {cancel && <button disabled={busy} onClick={cancel}>取消</button>}
  </div>
}

type SessionProps = { session: AdminSession; logout: (expired?: boolean) => void }

function Console({ session, logout }: SessionProps) {
  const health = useHealth(session)
  const jobs = useJobs(session)
  const seasons = useSeasons()
  const action = useAdminAction(session)
  const expired = [health.error, jobs.error, action.error].some(unauthorized)
  useEffect(() => { if (expired) logout(true) }, [expired, logout])
  const [choice, choose] = useState("")
  const [period, setPeriod] = useState<Period>("seasonal")
  const [count, setCount] = useState("20")
  const season = choice || seasons.data?.currentSeason || ""
  const options = [...new Set([
    season, ...(seasons.data?.openSeasons ?? []), ...(seasons.data?.seasons.map(s => s.season) ?? [])
  ].filter(Boolean))].sort().reverse()
  const active = jobs.data ? [...(jobs.data.current ? [jobs.data.current] : []), ...jobs.data.queue] : []
  const ids = new Set(active.map(job => job.jobId))
  const history = jobs.data?.items.filter(job => !ids.has(job.jobId)) ?? []
  const busy = action.isPending
  return <>
    <form className="admin-box" onSubmit={e => {
      e.preventDefault()
      action.mutate({ type: "run", body: { season, period, deepCount: Number(count) } })
    }}>
      <h2>新建榜单任务</h2>
      <div className="admin-fields">
        <label>季度<select value={season} onChange={e => choose(e.target.value)}>
          {options.map(s => <option key={s} value={s}>{formatSeason(s)}</option>)}
        </select></label>
        <label>周期<select value={period} onChange={e => setPeriod(e.target.value as Period)}>
          <option value="seasonal">季榜</option><option value="weekly">周榜</option>
        </select></label>
      </div>
      <label>深度采集作品数 <input type="number" required min="0" step="1" value={count}
        onChange={e => setCount(e.target.value)}/></label>
      <button className="admin-submit" disabled={!season || busy}>提交任务</button>
    </form>
    {[seasons, health, jobs].map((request, i) => request.error &&
      <p role="alert" key={i}>{["季度", "系统状态", "任务列表"][i]}加载失败
        <button type="button" onClick={() => request.refetch()}>重试</button>
      </p>)}
    {action.error && <p role="alert">操作失败 · {action.error.message}</p>}
    {(busy || action.data) && <p role="status">{busy ? "正在提交…" : action.data}</p>}
    <section className="admin-box">
      <div className="admin-head"><h2>任务队列</h2><small>{jobs.data?.running || jobs.data?.queue.length ? "每 4 秒更新" : "每 30 秒更新"}</small></div>
      {jobs.isPending && <p role="status">正在加载…</p>}
      {jobs.data && !active.length && <p>暂无进行中的任务</p>}
      {active.map(job => <JobRow key={job.jobId} job={job} busy={busy}
        cancel={() => action.mutate({ type: "cancel", jobId: job.jobId })}/>)}
    </section>
    <section className="admin-box">
      <h2>历史任务</h2>
      {history.map(job => <JobRow key={job.jobId} job={job}/>)}
      {jobs.data && !history.length && <p>暂无历史任务</p>}
    </section>
    <section className="admin-box">
      <div className="admin-head"><h2>系统状态</h2>
        <button disabled={busy} onClick={() => action.mutate({ type: "rebuild" })}>重建索引与快照</button>
      </div>
      {health.isPending && <p role="status">正在加载…</p>}
      {health.data && <details>
        <summary>查看运行信息与版本</summary>
        <pre>{JSON.stringify(health.data, null, 2)}</pre>
      </details>}
    </section>
  </>
}

function Gate({ session, logout }: SessionProps) {
  const auth = useSession(session)
  useEffect(() => {
    if (unauthorized(auth.error)) logout(true)
    else if (auth.data?.admin) storeToken(session.token)
  }, [auth.data, auth.error, session, logout])
  return <>
    <div className="admin-head"><h1>站长控制台</h1><button onClick={() => logout()}>退出登录</button></div>
    {auth.error ? <p role="alert">加载失败 · {auth.error.message} <button onClick={() => auth.refetch()}>重试</button></p>
      : auth.data?.admin ? <Console session={session} logout={logout}/> : <p role="status">正在验证口令…</p>}
  </>
}

export default function AdminPage() {
  useAura(null)
  const [session, setSession] = useState(() => {
    const token = readToken()
    return token ? login(token) : null
  })
  const [expired, setExpired] = useState(false)
  if (session) return <div className="admin"><Gate session={session} logout={(invalid = false) => {
    setExpired(invalid)
    storeToken()
    setSession(null)
  }}/></div>
  return <div className="admin"><form className="admin-box admin-login" onSubmit={e => {
    e.preventDefault()
    const token = String(new FormData(e.currentTarget).get("token") || "").trim()
    if (token) setSession(login(token))
  }}>
    <div><small>ANIHEAT · 站长控制台</small><h1>站长登录</h1></div>
    {expired && <p role="alert">口令无效或已过期，请重新登录</p>}
    <input required name="token" autoComplete="current-password" aria-label="站长口令" type="password" placeholder="请输入站长口令"/>
    <button className="admin-submit">登录控制台</button>
  </form></div>
}

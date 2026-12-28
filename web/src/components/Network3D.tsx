import { Clapperboard, Pause, Play, Route, X } from "lucide-react"
import { useCallback, useEffect, useMemo, useState } from "react"

import { NetworkScene, type Shot } from "@/components/NetworkScene"
import { Button } from "@/components/ui/button"
import { Skeleton } from "@/components/ui/skeleton"
import type { NetworkGeo, Plan, ScenarioSummary } from "@/lib/api"
import { dayTime, inr } from "@/lib/format"
import { type Journey, journeys } from "@/lib/motion"
import { useMotion } from "@/lib/queries"
import { cn } from "@/lib/utils"

interface Props {
  sid: string
  geo: NetworkGeo
  plan?: Plan
  planPending: boolean
  summary: ScenarioSummary
  counts: Record<string, number>
  closedHubs: Set<string>
  onHubClick: (hub: string) => void
  onUnavailable: () => void
}

interface Beat { seconds: number; shot: Shot; from: number; to: number; text: string; star?: Journey }

const LOOP_S = 36 // seconds to play the whole plan
const FOLLOW_S = 80

/** The plan in motion: a clock, a camera that can chase a parcel, and a guided story. */
export function Network3D({ sid, geo, plan, planPending, summary, counts, closedHubs, onHubClick, onUnavailable }: Props) {
  const motion = useMotion(sid, true)
  const start = summary.now_h
  const [t, setT] = useState(start)
  const [playing, setPlaying] = useState(false)
  const [followId, setFollowId] = useState<string | null>(null)
  const [beat, setBeat] = useState<number | null>(null)

  const trips = useMemo(() => (plan && motion.data ? journeys(plan.choices, motion.data) : []), [plan, motion.data])
  const end = useMemo(() => Math.min(Math.max(start + 1, ...trips.flatMap((j) => (j.done == null ? [] : [j.done]))), start + 72), [trips, start])
  // The most interesting parcels to ride along with: more transfers first.
  const riders = useMemo(() => trips.filter((j) => j.trips.length && j.done != null && j.done <= end).sort((a, b) => b.trips.length - a.trips.length || a.rides[0].dep - b.rides[0].dep), [trips, end])
  const story = useMemo(() => (plan && motion.data && trips.length ? tell(plan, trips, riders[0], counts, geo, motion.data.legs, start, end) : []), [plan, motion.data, trips, riders, counts, geo, start, end])
  const now = beat === null ? null : (story[beat] ?? null)
  const followed = now ? (now.star ?? riders[0] ?? null) : (trips.find((j) => j.id === followId) ?? null)
  const startHour = useMemo(() => {
    const ms = new Date(summary.start_at).getTime() / 3_600_000 + 5.5 // IST
    return ((ms % 24) + 24) % 24
  }, [summary.start_at])

  // A new plan or scenario starts the clock again.
  useEffect(() => { setT(start); setPlaying(false); setFollowId(null); setBeat(null) }, [sid, plan?.plan_id, start])

  const span = followId ? FOLLOW_S : LOOP_S
  useEffect(() => {
    if (!playing || now) return
    let raf = 0, last = performance.now()
    const tick = (at: number) => {
      raf = requestAnimationFrame(tick)
      if (at - last < 60) return // the scene glides between updates, so the page needn't re-render every frame
      const dt = Math.min(at - last, 250) / 1000
      last = at
      setT((x) => { const next = x + (dt * (end - start)) / span; return next >= end ? start : next })
    }
    raf = requestAnimationFrame(tick)
    return () => cancelAnimationFrame(raf)
  }, [playing, now, start, end, span])

  const stop = useCallback(() => { setBeat(null); setFollowId(null); setPlaying(false); setT(start) }, [start])
  const next = useCallback(() => setBeat((b) => (b === null || b + 1 >= story.length ? null : b + 1)), [story.length])
  useEffect(() => {
    if (!now) return
    let raf = 0, t0: number | null = null, last = 0
    const tick = (at: number) => {
      t0 ??= at
      const f = (at - t0) / (now.seconds * 1000)
      if (f >= 1) { next(); return }
      raf = requestAnimationFrame(tick)
      if (at - last < 50) return
      last = at
      setT(now.from + (now.to - now.from) * f)
    }
    raf = requestAnimationFrame(tick)
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && stop()
    window.addEventListener("keydown", onKey)
    return () => { cancelAnimationFrame(raf); window.removeEventListener("keydown", onKey) }
  }, [now, next, stop])

  function follow() {
    const i = riders.findIndex((j) => j.id === followId), j = riders[(i + 1) % riders.length]
    setFollowId(j.id)
    setT(Math.max(start, j.rides[0].dep - 1.5)) // just before it leaves
    setPlaying(true)
  }

  const shot = useMemo<Shot>(() => now?.shot ?? { cam: followId ? "follow" : "home" }, [now, followId])
  if (motion.isError) return <p className="p-4 text-sm text-critical" role="alert">Couldn't load truck times: {motion.error.message}</p>
  if (!motion.data || planPending) return <Skeleton className="h-full w-full" />

  const name = (h: string) => String(geo.features.find((f) => f.id === h)?.properties.name ?? h)
  const delivered = trips.filter((j) => j.done != null && j.done <= t).length
  return (
    <div className={cn("bg-background", now ? "fixed inset-0 z-50" : "relative h-full w-full")}>
      <NetworkScene geo={geo} motion={motion.data} journeys={trips} t={t} startHour={startHour} playing={playing || Boolean(now)} followed={followed} shot={shot}
        closedHubs={closedHubs} onHubClick={now ? undefined : onHubClick} onUnavailable={onUnavailable} />

      {!now && (
        <div className="absolute top-3 left-3 flex flex-wrap gap-2">
          {trips.length === 0 ? (
            <span className="glass-bar rounded-lg px-3 py-1.5 text-xs text-muted-foreground ring-1 ring-border/60">No plan yet. Press Plan now to see parcels move.</span>
          ) : (
            <>
              <Button size="sm" onClick={() => { setFollowId(null); setPlaying(false); setBeat(0) }}><Clapperboard className="size-4" aria-hidden /> Watch the story</Button>
              {riders.length > 0 && <Button size="sm" variant="outline" className="glass-bar" onClick={follow}><Route className="size-4" aria-hidden /> {followId ? "Next parcel" : "Follow a parcel"}</Button>}
              {followId && <Button size="sm" variant="outline" className="glass-bar" onClick={() => setFollowId(null)}><X className="size-4" aria-hidden /> Stop following</Button>}
            </>
          )}
        </div>
      )}

      {!now && trips.length > 0 && (
        <div className="glass-bar absolute inset-x-3 bottom-3 rounded-xl border px-3 py-2 shadow-sm">
          {followed && (
            <p className="mb-1.5 text-sm" aria-live="polite">
              <span className="font-medium">{followed.id}</span> · {name(followed.at)} to {name(followed.to)} on {followed.trips.length} {followed.trips.length === 1 ? "truck" : "trucks"} · {inr(followed.choice.cost_inr)}
            </p>
          )}
          <div className="flex items-center gap-3">
            <Button size="icon" variant={playing ? "secondary" : "default"} aria-label={playing ? "Pause" : "Play the plan"} onClick={() => setPlaying((p) => !p)}>
              {playing ? <Pause className="size-4" /> : <Play className="size-4" />}
            </Button>
            <input type="range" className="pb-range min-w-0 flex-1" min={start} max={end} step={0.1} value={t} aria-label="Time in the plan" aria-valuetext={dayTime(summary.start_at, t)}
              onChange={(e) => { setPlaying(false); setT(Number(e.target.value)) }} />
            <div className="shrink-0 text-right">
              <div className="text-sm font-semibold tabular-nums">{dayTime(summary.start_at, t)}</div>
              <div className="text-[11px] text-muted-foreground tabular-nums">{delivered} of {trips.length} at their hub</div>
            </div>
          </div>
          <div className="mt-1.5 flex flex-wrap gap-x-4 gap-y-1 text-[11px] text-muted-foreground">
            <Key color="#c58a4c">Waiting parcel</Key>
            <Key color="var(--s1)">Riding a scheduled truck</Key>
            <Key color="var(--s2)">Dedicated truck</Key>
            <Key color="var(--muted-foreground)">Other scheduled trucks</Key>
          </div>
        </div>
      )}

      {now && (
        <section aria-label="Story" className="surface absolute inset-x-3 bottom-4 mx-auto max-w-2xl p-4 shadow-xl sm:p-5">
          <div className="flex gap-1" aria-hidden>
            {story.map((b, i) => (
              <span key={i} className="h-1 overflow-hidden rounded-full bg-foreground/10" style={{ flex: b.seconds }}>
                <span className={cn("block h-full bg-s1", i < beat! ? "w-full" : i > beat! && "w-0")} style={i === beat ? { width: `${(100 * (t - b.from)) / (b.to - b.from || 1)}%` } : undefined} />
              </span>
            ))}
          </div>
          <p className="my-3 min-h-14 text-lg leading-snug font-semibold text-pretty sm:text-xl" aria-live="polite">{now.text}</p>
          <div className="flex items-center gap-2">
            <span className="mr-auto text-sm text-muted-foreground tabular-nums">{dayTime(summary.start_at, t)}</span>
            <Button variant="outline" size="sm" onClick={beat! + 1 < story.length ? next : stop}>{beat! + 1 < story.length ? "Next" : "Done"}</Button>
            <Button variant="ghost" size="icon" aria-label="Close the story" onClick={stop}><X className="size-4" /></Button>
          </div>
        </section>
      )}
    </div>
  )
}

function Key({ color, children }: { color: string; children: string }) {
  return <span className="flex items-center gap-1.5"><span className="inline-block size-2.5 rounded-[3px]" style={{ background: color }} aria-hidden />{children}</span>
}

/** Five shots, about 40 seconds. Every number is read from this plan. */
function tell(plan: Plan, trips: Journey[], star: Journey | undefined, counts: Record<string, number>, geo: NetworkGeo,
  legs: [string, string, string, string, number, number][], start: number, end: number): Beat[] {
  const at: Record<string, number> = {}
  for (const j of trips) at[j.at] = (at[j.at] ?? 0) + 1
  const worst = Object.keys(at).sort((a, b) => at[b] - at[a])[0]
  const name = (h: string) => String(geo.features.find((f) => f.id === h)?.properties.name ?? h)
  const out = legs.find((l) => l[2] === worst)?.[3] ?? geo.features.find((f) => f.properties.from_hub === worst)?.properties.to_hub
  const running = new Set(legs.map((l) => l[1])).size
  const onTime = trips.filter((j) => j.choice.delivered_h != null && j.choice.lateness_h <= 0).length
  const rides = plan.by_mode.PIGGYBACK ?? 0, trucks = plan.by_mode.DEDICATED ?? 0
  const waiting = counts[worst] ?? at[worst]
  const beats: Beat[] = [
    { seconds: 6, shot: { cam: "home" }, from: start, to: start + 0.01, text: `${trips.length} parcels are stranded across India. Each cardboard box is one of them.` },
    { seconds: 7, shot: { cam: "hub", hub: worst }, from: start, to: start + 0.3, text: `${at[worst]} of them are at ${name(worst)}, more than at any other hub.${waiting !== at[worst] ? "" : " Nobody had to report them: they were found from scans."}` },
    { seconds: 7, shot: out ? { cam: "road", hub: worst, to: String(out) } : { cam: "home" }, from: start + 0.3, to: start + 3, text: `${running.toLocaleString("en-IN")} scheduled truck trips are running or due in the next three days, and many have room to spare.` },
  ]
  if (star) beats.push({
    seconds: 12, shot: { cam: "follow" }, star, from: Math.max(start, star.rides[0].dep - 1), to: star.done! + 0.5,
    text: `So ${star.id} rides ${star.trips.length === 1 ? "one of them" : `${star.trips.length} of them`} from ${name(star.at)} to ${name(star.to)}, for ${inr(star.choice.cost_inr)}.`,
  })
  beats.push({
    seconds: 9, shot: { cam: "home" }, from: start + 1, to: end,
    text: `The whole plan: ${rides} on trucks already running${trucks ? `, ${trucks} on dedicated trucks` : ""}. It costs ${inr(plan.cost_inr)}, and ${onTime} of ${trips.length} are planned to arrive on time.`,
  })
  return beats
}

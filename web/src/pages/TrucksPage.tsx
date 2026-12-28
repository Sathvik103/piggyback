import { AlertTriangle, CircleCheck, Search, Truck, Wrench } from "lucide-react"
import { useCallback, useMemo, useState } from "react"
import { toast } from "sonner"

import { PageHeader } from "@/components/Metric"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Skeleton } from "@/components/ui/skeleton"
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table"
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group"
import type { AffectedParcel, TruckDetail, TruckRow } from "@/lib/api"
import { READ_ONLY_HINT, useAuth } from "@/lib/auth"
import { fromInputTime, inr, relative, shortTime, toInputTime, VEHICLE_LABEL, words } from "@/lib/format"
import { useBackOnRoad, useOutageCost, useScenarioSummary, useTakeOffRoad, useTruck, useTrucks } from "@/lib/queries"
import { useScenario } from "@/lib/scenario"
import { cn } from "@/lib/utils"
import { Empty } from "@/pages/QueuePage"

const INSET = "[&_td:first-child]:pl-4 [&_th:first-child]:pl-4" // line up with the headings
const plural = (n: number, one: string) => `${n.toLocaleString("en-IN")} ${one}${n === 1 ? "" : "s"}`

export function TrucksPage() {
  const { sid, grace } = useScenario()
  const summary = useScenarioSummary(sid)
  const trucks = useTrucks(sid, grace)
  const [view, setView] = useState<"all" | "off">("all")
  const [text, setText] = useState("")
  const [picked, setPicked] = useState<string | null>(null)

  const all = useMemo(() => trucks.data ?? [], [trucks.data])
  const off = all.filter((t) => t.outages.length > 0)
  const list = useMemo(() => {
    const q = text.replace(/\s/g, "").toLowerCase()
    return all
      .filter((t) => (view === "all" || t.outages.length > 0) && (!q || t.plate.replace(/\s/g, "").toLowerCase().includes(q)))
      .sort((a, b) => Number(b.outages.length > 0) - Number(a.outages.length > 0) || (a.next_departure_h ?? Infinity) - (b.next_departure_h ?? Infinity) || a.plate.localeCompare(b.plate))
  }, [all, view, text])
  // The picked truck stays open even when it moves in the list, or a filter hides it.
  const selected = all.find((t) => t.truck_id === picked) ?? list[0] ?? null

  // On narrow screens the truck sits below the list: bring it into view after a tap.
  const pick = useCallback((t: TruckRow) => {
    setPicked(t.truck_id)
    if (window.matchMedia("(max-width: 1023px)").matches) {
      setTimeout(() => document.querySelector(`[aria-label="Truck ${t.plate}"]`)?.scrollIntoView({ behavior: "smooth", block: "start" }), 50)
    }
  }, [])

  if (!sid) return <Empty title="No scenario yet" body="Create one in the Lab to get started." />
  const time = summary.data && { startAt: summary.data.start_at, nowH: summary.data.now_h }

  return (
    <div className="flex min-h-full flex-col gap-4 p-3 sm:p-4 lg:h-full lg:min-h-0">
      <PageHeader title="Trucks" description="Take a truck off the road and see which trips stop and which parcels lose their ride. Number plates are made up." />
      <div className="grid min-h-0 flex-1 grid-cols-1 gap-4 lg:grid-cols-[320px_minmax(0,1fr)]">
        <section aria-label="Trucks" className="flex h-[45dvh] min-h-[280px] flex-col overflow-hidden surface lg:h-auto">
          <div className="space-y-2 border-b p-3">
            <ToggleGroup type="single" value={view} onValueChange={(v) => v && setView(v as "all" | "off")} variant="outline" size="sm" className="w-full">
              <ToggleGroupItem value="all" className="flex-1">All {all.length}</ToggleGroupItem>
              <ToggleGroupItem value="off" className="flex-1">Off the road {off.length}</ToggleGroupItem>
            </ToggleGroup>
            <div className="relative">
              <Search className="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground" aria-hidden />
              <Input type="search" className="pl-8" placeholder="Number plate" aria-label="Find a truck by number plate" value={text} onChange={(e) => setText(e.target.value)} />
            </div>
          </div>
          <ul className="min-h-0 flex-1 overflow-y-auto">
            {trucks.isLoading || !time
              ? Array.from({ length: 8 }, (_, i) => <li key={i}><Skeleton className="m-3 h-10" /></li>)
              : list.length === 0
                ? <li className="p-6 text-center text-sm text-muted-foreground">{view === "off" && !text ? "Every truck is on the road." : "No truck matches."}</li>
                : list.map((t) => <li key={t.truck_id}><TruckButton t={t} {...time} active={t.truck_id === selected?.truck_id} onClick={() => pick(t)} /></li>)}
          </ul>
        </section>
        {trucks.isError ? (
          <Empty title="Couldn't load the trucks" body={trucks.error.message} />
        ) : selected && time ? (
          <TruckPanel key={selected.truck_id} truck={selected} {...time} />
        ) : (
          <Skeleton className="h-64" />
        )}
      </div>
    </div>
  )
}

function TruckButton({ t, startAt, nowH, active, onClick }: { t: TruckRow; startAt: string; nowH: number; active: boolean; onClick: () => void }) {
  const o = t.outages[0]
  return (
    <button
      type="button"
      onClick={onClick}
      aria-current={active || undefined}
      className={cn("block w-full border-b border-border/50 px-3.5 py-2.5 text-left transition-colors hover:bg-foreground/[0.025]", active && "bg-s1/[0.06]")}
    >
      <div className="flex items-baseline justify-between gap-2">
        <span className="text-sm font-medium tabular-nums">{t.plate}</span>
        <span className="text-xs text-muted-foreground">{VEHICLE_LABEL[t.vehicle_type] ?? t.vehicle_type}</span>
      </div>
      <div className={cn("text-xs", o ? "text-critical" : "text-muted-foreground")}>
        {o
          ? `Off the road ${o.from_h > nowH ? `from ${shortTime(startAt, o.from_h, nowH)}` : `until ${shortTime(startAt, o.until_h, nowH)}`} · ${plural(o.parcels, "parcel")}`
          : t.next_departure_h != null
            ? `Next trip ${shortTime(startAt, t.next_departure_h, nowH)}`
            : t.trips_ahead ? "On its last trip" : "No more trips planned"}
      </div>
    </button>
  )
}

const STATUS = {
  DONE: { label: "Done", className: "text-muted-foreground" },
  RUNNING: { label: "On the way", className: "text-good" },
  PLANNED: { label: "Planned", className: "" },
  STOPPED: { label: "Won't run", className: "text-critical" },
  CUT_SHORT: { label: "Cut short", className: "text-critical" },
} as const

function TruckPanel({ truck, startAt, nowH }: { truck: TruckRow; startAt: string; nowH: number }) {
  const { sid, grace } = useScenario()
  const detail = useTruck(sid, truck.truck_id, grace)
  const t = detail.data
  return (
    <section aria-label={`Truck ${truck.plate}`} className="min-w-0 space-y-4 lg:min-h-0 lg:overflow-y-auto">
      <div className="surface p-4 sm:p-5">
        <h2 className="flex items-center gap-2 text-lg font-semibold tracking-tight tabular-nums"><Truck className="size-5 text-s1" aria-hidden />{truck.plate}</h2>
        <p className="text-sm text-muted-foreground">{VEHICLE_LABEL[truck.vehicle_type] ?? truck.vehicle_type} truck · first trip from {truck.home_hub}</p>
        <OffRoadForm truck={truck} startAt={startAt} nowH={nowH} />
      </div>
      {detail.isError ? <Empty title="Couldn't load this truck" body={detail.error.message} /> : !t ? <Skeleton className="h-48" /> : (
        <>
          {t.outages.map((o) => <Outage key={o.outage_id} o={o} truck={truck} startAt={startAt} nowH={nowH} asOf={detail.dataUpdatedAt} />)}
          <div className="surface">
            <h3 className="border-b px-4 py-2.5 text-sm font-semibold">Trips</h3>
            <Table className={INSET}>
              <TableHeader>
                <TableRow><TableHead>Route</TableHead><TableHead>Leaves</TableHead><TableHead>Arrives</TableHead><TableHead>Status</TableHead></TableRow>
              </TableHeader>
              <TableBody>
                {t.trips.map((x) => (
                  <TableRow key={x.trip_id}>
                    <TableCell className="font-medium whitespace-normal">{x.route.join(" → ")}</TableCell>
                    <TableCell className="tabular-nums">{shortTime(startAt, x.departure_h, nowH)}</TableCell>
                    <TableCell className="tabular-nums">{shortTime(startAt, x.arrival_h, nowH)}</TableCell>
                    <TableCell className={STATUS[x.status].className}>{STATUS[x.status].label}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </div>
        </>
      )}
    </section>
  )
}

function OffRoadForm({ truck, startAt, nowH }: { truck: TruckRow; startAt: string; nowH: number }) {
  const { sid, grace } = useScenario()
  const { canEdit } = useAuth()
  const take = useTakeOffRoad(sid, truck.truck_id, grace)
  const [from, setFrom] = useState(() => toInputTime(startAt, nowH))
  const [until, setUntil] = useState(() => toInputTime(startAt, nowH + 24))
  const [reason, setReason] = useState("")
  const [error, setError] = useState<string | null>(null)

  const submit = (e: React.FormEvent) => {
    e.preventDefault()
    let a = fromInputTime(startAt, from)
    const b = fromInputTime(startAt, until)
    if (a < nowH && nowH - a < 1 / 60) a = nowH // the field has no seconds
    const problem = Number.isNaN(a) || Number.isNaN(b) ? "Fill in both times."
      : a < nowH ? `It can't start before now, ${shortTime(startAt, nowH, nowH)}.`
      : b <= a ? "The truck has to come back after it goes off the road." : null
    setError(problem)
    if (problem) return
    take.mutate({ from_h: a, until_h: b, reason }, {
      onSuccess: (t) => {
        const o = t.outages.reduce((x, y) => (y.outage_id > x.outage_id ? y : x))
        toast.success(`${t.plate} is off the road`, { description: `${plural(o.trips_stopped, "trip")} stopped. ${plural(o.parcels.length, "parcel")} affected.` })
        setReason("")
      },
      onError: (err) => setError(err.message),
    })
  }

  return (
    <form onSubmit={submit} className="mt-4 space-y-3 border-t pt-4" aria-label="Take off the road">
      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-[1fr_1fr_1.4fr_auto] xl:items-end">
        <label className="min-w-0 text-xs text-muted-foreground">Off the road from (IST)
          <Input type="datetime-local" required className="mt-1 text-foreground" value={from} onChange={(e) => setFrom(e.target.value)} disabled={!canEdit} />
        </label>
        <label className="min-w-0 text-xs text-muted-foreground">Back on (IST)
          <Input type="datetime-local" required className="mt-1 text-foreground" value={until} onChange={(e) => setUntil(e.target.value)} disabled={!canEdit} />
        </label>
        <label className="min-w-0 text-xs text-muted-foreground sm:col-span-2 xl:col-span-1">Reason (optional)
          <Input className="mt-1 text-foreground" maxLength={200} placeholder="Accident repair" value={reason} onChange={(e) => setReason(e.target.value)} disabled={!canEdit} />
        </label>
        <Button type="submit" disabled={!canEdit || take.isPending} title={canEdit ? undefined : READ_ONLY_HINT} className="sm:col-span-2 sm:justify-self-start xl:col-span-1">
          <Wrench className="size-4" aria-hidden />{take.isPending ? "Saving…" : "Take off the road"}
        </Button>
      </div>
      {error && <p role="alert" className="text-sm text-critical">{error}</p>}
      {!canEdit && <p className="text-xs text-muted-foreground">{READ_ONLY_HINT}</p>}
    </form>
  )
}

function Outage({ o, truck, startAt, nowH, asOf }: { o: TruckDetail["outages"][number]; truck: TruckRow; startAt: string; nowH: number; asOf: number }) {
  const { sid, grace } = useScenario()
  const { canEdit } = useAuth()
  const back = useBackOnRoad(sid, truck.truck_id, grace)
  return (
    <section className="surface" aria-label="Off the road">
      <div className="flex flex-wrap items-start justify-between gap-3 p-4">
        <div className="min-w-0">
          <h3 className="flex items-center gap-1.5 text-sm font-semibold text-critical">
            <AlertTriangle className="size-4 shrink-0" aria-hidden />
            Off the road, {shortTime(startAt, o.from_h, nowH)} to {shortTime(startAt, o.until_h, nowH)}
          </h3>
          <p className="text-sm break-words text-muted-foreground">{o.reason ? `${o.reason} · ` : ""}reported by {o.reported_by}</p>
        </div>
        <Button variant="outline" size="sm" disabled={!canEdit || back.isPending} title={canEdit ? undefined : READ_ONLY_HINT}
          onClick={() => back.mutate(o.outage_id, {
            onSuccess: () => toast.success(`${truck.plate} is back on the road`, { description: "Its trips run again." }),
            onError: (e) => toast.error("Couldn't put it back", { description: e.message }),
          })}>
          <CircleCheck className="size-4" aria-hidden /> Put back on the road
        </Button>
      </div>
      <div className="border-t px-4 py-3 text-sm">
        <p className="font-medium">
          {o.trips_stopped === 0 ? "No trips fall in this time." : `${plural(o.trips_stopped, "trip")} won't run in full. ${o.parcels.length ? `${plural(o.parcels.length, "parcel")} ${o.parcels.length === 1 ? "loses its" : "lose their"} ride.` : "No parcels are booked on them."}`}
        </p>
        {o.trips_stopped > 0 && (
          <p className="text-xs text-muted-foreground">
            New plans and options won't use this truck. Parcels already stranded are in the queue. The rest aren't there yet, because they haven't missed their truck.
          </p>
        )}
      </div>
      {o.parcels.some((p) => !p.flagged) && <Cost truckId={truck.truck_id} outageId={o.outage_id} vehicle={VEHICLE_LABEL[truck.vehicle_type] ?? "similar"} asOf={asOf} />}
      {o.parcels.length > 0 && <Parcels rows={o.parcels} startAt={startAt} nowH={nowH} />}
    </section>
  )
}

/** Two ways to get the parcels moving: on other trucks, or on a hired one. */
function Cost({ truckId, outageId, vehicle, asOf }: { truckId: string; outageId: number; vehicle: string; asOf: number }) {
  const { sid, grace } = useScenario()
  const cost = useOutageCost(sid, truckId, grace, outageId, asOf)
  const c = cost.data
  if (cost.isError) return <p className="border-t px-4 py-3 text-sm text-muted-foreground">Couldn't work out the cost. {cost.error.message}</p>
  if (!c) return <div className="border-t px-4 py-3"><Skeleton className="h-16" /><span className="sr-only" role="status">Working out the cost</span></div>
  const ways = [
    c.on_other_trucks && `${c.on_other_trucks} on other trucks`,
    c.sent_specially && `${c.sent_specially} by a vehicle sent for one parcel`,
    c.waiting && `${c.waiting} left waiting, with no route worth its price`,
  ].filter(Boolean).join(", ")
  return (
    <div className="border-t px-4 py-3 text-sm" role="group" aria-label="What it would cost">
      <dl className="grid gap-x-6 gap-y-3 sm:grid-cols-2">
        <div>
          <dt className="text-muted-foreground">Move {c.parcels === 1 ? "the parcel" : `the ${c.parcels} parcels`} another way</dt>
          <dd>
            <span className="text-lg font-semibold tabular-nums">{inr(c.money_inr)}</span>
            <span className="block text-xs text-muted-foreground">
              {ways}. {c.late_h >= 0.5 ? `${plural(Math.round(c.late_h), "extra hour")} late in all.` : "None later than booked."}
            </span>
          </dd>
        </div>
        <div>
          <dt className="text-muted-foreground">Or hire a {vehicle} truck for the stopped trips</dt>
          <dd>
            <span className="text-lg font-semibold tabular-nums">{inr(c.hire.money_inr)}</span>
            <span className="block text-xs text-muted-foreground">{c.hire.km.toLocaleString("en-IN")} km at {inr(c.hire.inr_per_km)} a km, if one is free in time.</span>
          </dd>
        </div>
      </dl>
      <p className="mt-2 text-xs text-muted-foreground">
        Estimates from assumed prices. Nothing is booked.{c.in_queue > 0 && ` Leaves out ${plural(c.in_queue, "parcel")} already in the queue.`} Other freight on this truck isn't tracked, so it isn't counted.
      </p>
    </div>
  )
}

function where(p: AffectedParcel): string {
  if (p.booked_by === "RECOVERY") return "Accepted recovery: revoke it in the queue"
  if (p.on_board) return "On this truck now"
  if (p.flagged) return `In the queue: ${words(p.flagged).toLowerCase()}`
  return `Booked from ${p.from_hub}`
}

function Parcels({ rows, startAt, nowH }: { rows: AffectedParcel[]; startAt: string; nowH: number }) {
  return (
    <div className="max-h-80 overflow-y-auto border-t focus-visible:outline-2 focus-visible:outline-ring/50" tabIndex={0} role="region" aria-label="Parcels without a ride">
      <Table className={INSET}>
        <TableHeader>
          <TableRow><TableHead>Parcel</TableHead><TableHead>Due</TableHead><TableHead>Now</TableHead></TableRow>
        </TableHeader>
        <TableBody>
          {rows.map((p) => (
            <TableRow key={p.shipment_id}>
              <TableCell>
                <span className="font-medium">{p.shipment_id}</span>
                <span className="block text-xs text-muted-foreground">{words(p.priority)} to {p.dest_hub}</span>
              </TableCell>
              <TableCell className={cn("tabular-nums", p.deadline_h - nowH < 12 && "text-critical")}>
                {shortTime(startAt, p.deadline_h, nowH)}
                <span className="block text-xs">{relative(p.deadline_h - nowH)}</span>
              </TableCell>
              <TableCell className={cn("whitespace-normal", p.booked_by === "RECOVERY" && "text-critical")}>{where(p)}</TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </div>
  )
}

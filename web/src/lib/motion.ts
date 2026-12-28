// Where every parcel in a plan is at any moment, from the legs it rides.
import type { Motion, RecoveryOption } from "@/lib/api"

export type XY = [number, number]

interface Ride {
  /** Parcels on the same vehicle share a key, so they are drawn on one truck. */
  key: string
  from: string
  to: string
  dep: number
  arr: number
  dedicated: boolean
}

export interface Journey {
  id: string
  at: string
  to: string
  rides: Ride[]
  /** Trips ridden, in order (a trip can cover several legs). */
  trips: string[]
  done: number | null
  choice: RecoveryOption
}

export interface Place {
  hub?: string
  done?: boolean
  key?: string
  dedicated?: boolean
  x?: number
  y?: number
  turn?: number
}

export function journeys(choices: RecoveryOption[], motion: Motion): Journey[] {
  const legs = new Map(motion.legs.map((l) => [l[0], l]))
  // `delivered_h` includes the last-mile step after the truck arrives. It is the same for
  // every option, so read it off a ride and take it away from dedicated trucks too.
  const ride = choices.find((c) => c.mode === "PIGGYBACK" && c.delivered_h != null && legs.has(c.legs.at(-1)!))
  const lastMile = ride ? Math.max(ride.delivered_h! - legs.get(ride.legs.at(-1)!)![5], 0) : 0
  return choices.map((c) => {
    let rides: Ride[] = []
    const trips: string[] = []
    if (c.mode === "PIGGYBACK") {
      for (const id of c.legs) {
        const l = legs.get(id)
        if (!l) break // beyond the window: the parcel stays put on screen
        rides.push({ key: l[1], from: l[2], to: l[3], dep: l[4], arr: l[5], dedicated: false })
        if (trips.at(-1) !== l[1]) trips.push(l[1])
      }
    } else if (c.mode === "DEDICATED" && c.depart_h != null && c.delivered_h != null) {
      const [a, b] = [c.route[0], c.route[c.route.length - 1]]
      rides = [{ key: `truck-${c.shipment_id}`, from: a, to: b, dep: c.depart_h, arr: Math.max(c.delivered_h - lastMile, c.depart_h + 0.1), dedicated: true }]
    }
    const last = rides.at(-1)
    return {
      id: c.shipment_id, at: c.from_hub, to: c.route.at(-1) ?? c.from_hub, rides, trips, choice: c,
      done: last && last.to === (c.route.at(-1) ?? "") ? last.arr : c.mode === "LOCAL" ? c.delivered_h : null,
    }
  })
}

const between = (a: XY, b: XY, f: number) => ({ x: a[0] + (b[0] - a[0]) * f, y: a[1] + (b[1] - a[1]) * f, turn: Math.atan2(b[1] - a[1], b[0] - a[0]) })

export function locate(j: Journey, t: number, xy: Record<string, XY>): Place {
  let hub = j.at
  for (const r of j.rides) {
    if (t < r.dep) return { hub }
    if (t < r.arr) return { ...between(xy[r.from], xy[r.to], (t - r.dep) / (r.arr - r.dep)), key: r.key, dedicated: r.dedicated }
    hub = r.to
  }
  return { hub, done: j.done != null && t >= j.done }
}

export function onRoad(l: Motion["legs"][number], t: number, xy: Record<string, XY>) {
  const [, , from, to, dep, arr] = l
  return t >= dep && t < arr && xy[from] && xy[to] ? between(xy[from], xy[to], (t - dep) / (arr - dep)) : null
}

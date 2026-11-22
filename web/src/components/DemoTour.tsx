import { ArrowLeft, ArrowRight, X } from "lucide-react"
import { useCallback, useEffect, useState } from "react"
import { useNavigate } from "react-router"

import { Button } from "@/components/ui/button"
import { useAuth } from "@/lib/auth"
import { cn } from "@/lib/utils"

export const OPEN_TOUR_EVENT = "piggyback:open-tour"

const STEPS: { to: string; title: string; body: string }[] = [
  {
    to: "/",
    title: "Stranded parcels, most urgent first",
    body: "Each row is a parcel the detector flagged from its scans: held at a hub, mis-sorted, or left behind by a late truck. Pick one to see what happened and where it probably is.",
  },
  {
    to: "/",
    title: "Accept, pick an alternative, or dismiss",
    body: "The plan puts each parcel on a truck already running with spare room, priced by how likely its connections are to hold. Accept it (A), choose another option (1–9), or dismiss a false alarm (D). Accepting reserves real space on that truck. Try it.",
  },
  {
    to: "/network",
    title: "The whole network at once",
    body: "Every recovery in the plan, flowing along the lanes. Dashed lines are dedicated trucks and delayed lanes; the legend tells them apart. Select a hub to see its departures with free space.",
  },
  {
    to: "/replay",
    title: "A whole shift, hour by hour",
    body: "Press play to watch Piggyback and next-service rebooking, what carriers' systems typically do today, work the same simulated day as parcels strand and bookings break.",
  },
  {
    to: "/benchmark",
    title: "How we know it works",
    body: "180 paired scenarios, six stress conditions and 20 whole shifts, with confidence intervals, and the results that didn't go Piggyback's way.",
  },
]

function seenKey(sandbox: string) {
  return `piggyback.tour.${sandbox}`
}

/** A short, non-modal walkthrough for demo guests: opens on their first visit, and
 *  from the header's Tour button any time after. */
export function DemoTour() {
  const { user, isGuest } = useAuth()
  const navigate = useNavigate()
  const [step, setStep] = useState<number | null>(null)

  useEffect(() => {
    if (!isGuest || !user.sandbox) return
    let seen = false
    try {
      seen = localStorage.getItem(seenKey(user.sandbox)) === "1"
    } catch {
      /* storage blocked: show the tour */
    }
    if (!seen) setStep(0)
  }, [isGuest, user.sandbox])

  useEffect(() => {
    const open = () => {
      setStep(0)
      navigate(STEPS[0].to)
    }
    window.addEventListener(OPEN_TOUR_EVENT, open)
    return () => window.removeEventListener(OPEN_TOUR_EVENT, open)
  }, [navigate])

  const close = useCallback(() => {
    setStep(null)
    try {
      if (user.sandbox) localStorage.setItem(seenKey(user.sandbox), "1")
    } catch {
      /* not remembered; fine */
    }
  }, [user.sandbox])

  const go = (i: number) => {
    setStep(i)
    navigate(STEPS[i].to)
  }

  useEffect(() => {
    if (step === null) return
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && close()
    window.addEventListener("keydown", onKey)
    return () => window.removeEventListener("keydown", onKey)
  }, [step, close])

  if (!isGuest || step === null) return null
  const s = STEPS[step]
  const last = step === STEPS.length - 1
  return (
    <section
      role="dialog"
      aria-modal="false"
      aria-labelledby="tour-title"
      className="surface fixed right-4 bottom-20 z-40 w-[min(22rem,calc(100vw-2rem))] p-4 shadow-xl md:right-6 md:bottom-6"
    >
      <div className="mb-2 flex items-center justify-between gap-2">
        <span className="text-xs font-medium text-s1">
          Tour · {step + 1} of {STEPS.length}
        </span>
        <Button variant="ghost" size="icon" className="-mr-2 size-7" onClick={close} aria-label="End tour">
          <X className="size-4" aria-hidden />
        </Button>
      </div>
      <h2 id="tour-title" className="text-sm font-semibold">
        {s.title}
      </h2>
      <p className="mt-1.5 text-sm text-muted-foreground">{s.body}</p>
      <div className="mt-4 flex items-center justify-between gap-2">
        <div className="flex gap-1" aria-hidden>
          {STEPS.map((_, i) => (
            <span key={i} className={cn("h-1.5 w-4 rounded-full bg-foreground/10", i <= step && "bg-s1")} />
          ))}
        </div>
        <div className="flex gap-2">
          {step > 0 && (
            <Button variant="ghost" size="sm" onClick={() => go(step - 1)}>
              <ArrowLeft className="size-4" aria-hidden /> Back
            </Button>
          )}
          <Button size="sm" onClick={() => (last ? close() : go(step + 1))}>
            {last ? "Done" : "Next"} {!last && <ArrowRight className="size-4" aria-hidden />}
          </Button>
        </div>
      </div>
    </section>
  )
}

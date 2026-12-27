// Decisions, plans and truck outages made in this tab, so their echo from the live event stream
// refreshes data without announcing our own work back to us.
const decisions = new Set<number>()
const plans = new Set<string>()
const outages = new Set<string>()

export const mine = {
  addDecision: (id: number) => void decisions.add(id),
  addPlan: (id: string) => void plans.add(id),
  /** `off`: taken off the road here, or put back. */
  addOutage: (id: number, off: boolean) => void outages.add(`${id}:${off}`),
  takeOutage: (id: number, off: boolean) => outages.delete(`${id}:${off}`),
  /** True (once) if this decision was made here. */
  takeDecision: (id: number) => decisions.delete(id),
  /** True (once) if this plan was made here. */
  takePlan: (id: string) => plans.delete(id),
}

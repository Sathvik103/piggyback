import type { Page } from "@playwright/test"

import { expect, SCENARIO, storageFor, test } from "./fixtures"

type Truck = { truck_id: string; plate: string; outages: { outage_id: number }[] }
const URL = `/scenarios/${SCENARIO}/trucks`
const trucks = async (page: Page): Promise<Truck[]> => (await page.request.get(URL)).json()

/** The truck carrying the first piggyback recovery of the newest plan, and that parcel. */
async function planned(page: Page) {
  const plans = await (await page.request.get(`/scenarios/${SCENARIO}/plans`)).json()
  const plan = await (await page.request.get(`/scenarios/${SCENARIO}/plans/${plans.at(-1).plan_id}`)).json()
  const trip = (c: { legs: string[] }) => c.legs[0].slice(0, c.legs[0].lastIndexOf("-"))
  const open = await (await page.request.get(`/scenarios/${SCENARIO}/detections?status=open&limit=5000`)).json()
  const waiting = new Set(open.items.map((d: { shipment_id: string }) => d.shipment_id))
  const choice = plan.choices.find((c: { mode: string; shipment_id: string }) => c.mode === "PIGGYBACK" && waiting.has(c.shipment_id))
  for (const t of await trucks(page)) {
    const d = await (await page.request.get(`${URL}/${t.truck_id}`)).json()
    if (d.trips.some((x: { trip_id: string }) => x.trip_id === trip(choice))) return { truck: t, shipment: choice.shipment_id as string }
  }
  throw new Error("no truck runs the planned trip")
}

/** Leave every truck on the road, so tests stay repeatable. */
test.afterEach(async ({ page }) => {
  for (const t of await trucks(page)) for (const o of t.outages) await page.request.post(`${URL}/${t.truck_id}/outages/${o.outage_id}/end`)
})

test("a truck goes off the road, its trips stop, and it comes back", async ({ page, errors }) => {
  const { truck, shipment } = await planned(page)
  await page.goto("/app/#/trucks")
  await page.getByRole("searchbox", { name: "Find a truck by number plate" }).fill(truck.plate.replaceAll(" ", "").toLowerCase())
  await page.getByRole("region", { name: "Trucks", exact: true }).getByRole("button", { name: new RegExp(truck.plate) }).click()
  const panel = page.getByRole("region", { name: `Truck ${truck.plate}` })

  // Times that make no sense are caught before anything is saved.
  const until = panel.getByLabel("Back on (IST)")
  await until.fill("2026-11-03T11:00")
  await panel.getByRole("button", { name: "Take off the road" }).click()
  await expect(panel.getByRole("alert")).toHaveText(/has to come back after/)

  await until.fill("2026-11-07T12:00")
  await panel.getByLabel("Reason (optional)").fill("Accident repair")
  await panel.getByRole("button", { name: "Take off the road" }).click()
  await expect(page.getByText(`${truck.plate} is off the road`)).toBeVisible()
  await expect(panel.getByText("Accident repair")).toBeVisible()
  await expect(panel.getByText(/^(Won't run|Cut short)$/).first()).toBeVisible()
  await expect(page.getByRole("radio", { name: "Off the road 1" })).toBeVisible()

  // Both ways to get its parcels moving are priced, and the page shows what the API says.
  const cost = panel.getByRole("group", { name: "What it would cost" })
  await expect(cost.getByText("Nothing is booked.")).toBeVisible()
  const off = (await trucks(page)).find((t) => t.truck_id === truck.truck_id)!
  const api = await (await page.request.get(`${URL}/${truck.truck_id}/outages/${off.outages[0].outage_id}/cost`)).json()
  for (const n of [api.money_inr, api.hire.money_inr]) await expect(cost.getByText(`₹${n.toLocaleString("en-IN")}`, { exact: true })).toBeVisible()

  // The queue no longer recommends it for the parcel the plan had put on it.
  await page.goto("/app/#/")
  await page.getByRole("listbox", { name: "Shipments" }).locator(`[data-id="${shipment}"]`).click()
  const card = page.getByRole("region", { name: `Recovery for ${shipment}` })
  await expect(card.getByText("Best now")).toBeVisible()
  await expect(card.getByText("Plan's pick")).toHaveCount(0)

  await page.goto("/app/#/trucks")
  await page.getByRole("radio", { name: /^Off the road/ }).click()
  await panel.getByRole("button", { name: "Put back on the road" }).click()
  await expect(page.getByText(`${truck.plate} is back on the road`)).toBeVisible()
  await expect(page.getByText("Every truck is on the road.")).toBeVisible()
  await expect(panel.getByText(/^(Won't run|Cut short)$/)).toHaveCount(0)
  void errors
})

test("another operator sees it live, and an accepted recovery on it is flagged", async ({ page, browser, errors }) => {
  const { truck, shipment } = await planned(page)
  const plans = await (await page.request.get(`/scenarios/${SCENARIO}/plans`)).json()
  const accepted = await page.request.post(`/scenarios/${SCENARIO}/decisions`, { data: { shipment_id: shipment, action: "ACCEPT", plan_id: plans.at(-1).plan_id } })
  expect(accepted.status()).toBe(201)
  const other = await browser.newContext({ storageState: storageFor("operator") })
  try {
    await page.goto("/app/")
    await expect(page.locator('[data-live="live"]')).toBeVisible()
    await page.getByRole("radio", { name: /^Decided/ }).click()
    await page.getByRole("listbox", { name: "Shipments" }).locator(`[data-id="${shipment}"]`).click()
    const card = page.getByRole("region", { name: `Recovery for ${shipment}` })
    await expect(card.getByText(/Accepted:/)).toBeVisible()
    await expect(card.getByText(/is off the road/)).toHaveCount(0)

    const r = await other.request.post(`${URL}/${truck.truck_id}/outages`, { data: { from_h: 36, until_h: 130, reason: "" } })
    expect(r.status()).toBe(201)
    await expect(card.getByText(`${truck.plate} is off the road, so this won't run. Revoke it to pick another option.`)).toBeVisible()
    await expect(page.getByText("A truck was taken off the road in another session")).toBeVisible()
  } finally {
    await page.request.post(`/scenarios/${SCENARIO}/decisions`, { data: { shipment_id: shipment, action: "REVOKE" } })
    await other.close()
  }
  void errors
})

test.describe("read-only", () => {
  test.use({ storageState: storageFor("viewer") })
  test("a viewer can look at trucks but not take one off the road", async ({ page, errors }) => {
    await page.goto("/app/#/trucks")
    await expect(page.getByRole("button", { name: "Take off the road" })).toBeDisabled()
    await expect(page.getByText("Read-only access").first()).toBeVisible()
    void errors
  })
})

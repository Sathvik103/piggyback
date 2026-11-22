import AxeBuilder from "@axe-core/playwright"

import { expect, test } from "./fixtures"

// Demo mode (the API started with PIGGYBACK_DEMO_TEMPLATE): a visitor tries the console as
// a guest in a private copy, with a guided tour. Skipped when demo mode is off.
test.describe("demo guest", () => {
  test.use({ storageState: { cookies: [], origins: [] }, signedOutErrorsOk: true })

  test.beforeEach(async ({ request }) => {
    const config = await (await request.get("/auth/config")).json()
    test.skip(!config.demo, "demo mode is off on this API")
  })

  test("tries the demo: a private copy, a tour, and decisions nobody else sees", async ({ page, errors }) => {
    await page.goto("/app/")
    await page.getByRole("button", { name: "Try the demo" }).click()

    // Lands in the queue of their own copy, with the tour open.
    await expect(page.getByText("Needs a decision")).toBeVisible()
    await expect(page.getByText("Demo · your copy")).toBeVisible()
    await expect(page.getByRole("combobox", { name: "Scenario" })).toHaveCount(0)
    const tour = page.getByRole("dialog", { name: /Stranded parcels/ })
    await expect(tour).toBeVisible()
    const axe = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]).exclude(".maplibregl-canvas").analyze()
    expect(axe.violations.map((v) => `${v.id} ${v.nodes[0]?.target.join(" ")}`)).toEqual([])

    // The tour walks the pages, and can be reopened.
    await tour.getByRole("button", { name: "Next" }).click()
    await page.getByRole("dialog").getByRole("button", { name: "Next" }).click()
    await expect(page).toHaveURL(/#\/network$/)
    await page.getByRole("dialog").getByRole("button", { name: "End tour" }).click()
    await expect(page.getByRole("dialog")).toHaveCount(0)
    await page.getByRole("button", { name: "Tour" }).click()
    await expect(page).toHaveURL(/#\/$/)
    await page.getByRole("dialog").getByRole("button", { name: "End tour" }).click()

    // Works the queue like an operator; the decision stays in the guest's copy.
    const card = page.getByRole("region", { name: /^Recovery for / })
    const id = (await card.getAttribute("aria-label"))!.replace("Recovery for ", "")
    await card.getByRole("button", { name: /Dismiss flag/ }).click()
    await expect(page.getByText(`${id} dismissed`)).toBeVisible()
    const me = await (await page.request.get("/auth/me")).json()
    expect(me.role).toBe("guest")
    const theirs = await (await page.request.get(`/scenarios/${me.sandbox}/decisions`)).json()
    expect(theirs.map((d: { shipment_id: string }) => d.shipment_id)).toContain(id)
    expect((await page.request.get("/scenarios/e2e/decisions")).status()).toBe(404) // nothing else is visible
    void errors
  })
})

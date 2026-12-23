import { expect, test } from "./fixtures"

// The 3D view runs on software WebGL in CI, so give it time to draw its first frame.
test.use({ launchOptions: { args: ["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"] } })

const scene = '[data-scene-ready="true"]'

test("the 3D view plays the plan and follows a parcel", async ({ page, errors }) => {
  test.slow()
  await page.goto("/app/#/network")
  await page.getByRole("radio", { name: "3D" }).click()
  await expect(page.locator(scene)).toBeVisible({ timeout: 60_000 })

  const clock = page.getByRole("slider", { name: "Time in the plan" })
  const before = await clock.inputValue()
  await page.getByRole("button", { name: "Play the plan" }).click()
  await expect.poll(() => clock.inputValue(), { timeout: 20_000 }).not.toBe(before)
  await page.getByRole("button", { name: "Pause" }).click()

  await page.getByRole("button", { name: "Follow a parcel" }).click()
  await expect(page.getByText(/ on \d+ trucks? · ₹/)).toBeVisible()
  await page.getByRole("button", { name: "Stop following" }).click()

  await page.getByRole("radio", { name: "Map" }).click()
  await expect(page.locator('[aria-label="Network map"][data-map-ready="true"]')).toBeVisible()
  void errors
})

test("the story steps through its shots and closes with Escape", async ({ page, errors }) => {
  test.slow()
  await page.goto("/app/#/network")
  await page.getByRole("radio", { name: "3D" }).click()
  await expect(page.locator(scene)).toBeVisible({ timeout: 60_000 })
  await page.getByRole("button", { name: "Watch the story" }).click()
  const story = page.getByRole("region", { name: "Story" })
  await expect(story).toContainText("parcels are stranded across India")
  await story.getByRole("button", { name: "Next" }).click()
  await expect(story).not.toContainText("parcels are stranded across India") // the clock keeps running, so any later shot will do
  await page.keyboard.press("Escape")
  await expect(story).toBeHidden()
  await expect(page.getByRole("button", { name: "Watch the story" })).toBeVisible()
  void errors
})

test("without WebGL, 3D falls back to the map and says why", async ({ page }) => {
  // The map needs WebGL too, so refuse only contexts created after the page has settled.
  await page.goto("/app/#/network")
  await expect(page.locator('[aria-label="Network map"][data-map-ready="true"]')).toBeVisible()
  await page.evaluate(() => {
    const real = HTMLCanvasElement.prototype.getContext as (...a: unknown[]) => unknown
    let refuse = true
    HTMLCanvasElement.prototype.getContext = function (this: HTMLCanvasElement, ...a: unknown[]) {
      if (refuse && String(a[0]).startsWith("webgl")) { setTimeout(() => { refuse = false }); return null }
      return real.apply(this, a)
    } as typeof HTMLCanvasElement.prototype.getContext
  })
  await page.getByRole("radio", { name: "3D" }).click()
  await expect(page.getByText("This device can't show the 3D view.")).toBeVisible({ timeout: 30_000 })
})

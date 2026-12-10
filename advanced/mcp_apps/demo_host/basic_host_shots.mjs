// Chụp review_case trong ext-apps examples/basic-host (http://localhost:8080) bằng headless Edge.
// EXT_APPS=/path/to/ext-apps node basic_host_shots.mjs <outdir> L3A_MOCK_022 L3A_MOCK_007:NEEDS_HUMAN_REVIEW
// "CASE:REASON" = sau khi render thì bấm "Flag case" trong view với reason_code đó.
const { chromium } = await import(`${process.env.EXT_APPS}/node_modules/playwright/index.mjs`);

const [outdir, ...cases] = process.argv.slice(2);
const browser = await chromium.launch({
  executablePath: "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
  headless: true,
});

for (const spec of cases) {
  const [caseId, flag] = spec.split(":");
  const page = await browser.newPage({ viewport: { width: 1400, height: 1000 } });
  await page.goto("http://localhost:8080/?theme=hide");
  const select = page.locator("form select").nth(1);
  await select.locator("option", { hasText: "review_case" }).waitFor({ state: "attached" });
  console.log(`[${caseId}] tool model thấy:`, await select.locator("option").allTextContents());
  await select.selectOption("review_case");
  await page.locator("form textarea").fill(JSON.stringify({ case_id: caseId }));
  await page.locator("form button[type=submit]").click();

  // host -> sandbox proxy (:8081) -> view (srcdoc)
  const view = page.frameLocator("iframe").first().frameLocator("iframe").first();
  await view.locator("#details, #error:not(:empty)").first().waitFor({ timeout: 15000 });
  if (flag) {
    await view.locator("#reason").fill(flag);
    await view.locator("#flag-btn").click();
    await view.locator("#flag-status.ok, #flag-status.err").waitFor({ timeout: 10000 });
    console.log(`[${caseId}]`, await view.locator("#flag-status").textContent());
  }
  await page.waitForTimeout(800); // chờ size-changed chỉnh chiều cao iframe
  const file = `${outdir}/${caseId}${flag ? "_flagged" : ""}.png`;
  await page.screenshot({ path: file, fullPage: true });
  console.log("saved", file);
  await page.close();
}
await browser.close();

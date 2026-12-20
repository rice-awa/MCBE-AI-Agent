async (page) => {
  // HARNESS=strip pnpm harness 后在 dev/strip.html 运行：playwright-cli run-code "$(cat dev/strip.check.js)"
  const canvas = page.locator(".strip-canvas");
  const player = page.locator('[data-step-id="req-1:user:0"]');
  const selected = page.locator(".strip-mark.is-selected");
  const range = page.locator(".strip-filter-chip");
  for (const mode of ["等宽", "按耗时", "实际时间"]) {
    await page.getByRole("button", { name: mode }).click();
    await player.click();
    if ((await selected.getAttribute("data-step-id")) !== "req-1:user:0") {
      throw new Error(mode + "：单击没有选中玩家消息");
    }
    const { x, y, width } = await canvas.boundingBox();
    await page.mouse.move(x + width * 0.6, y + 24);
    await page.mouse.down();
    await page.mouse.move(x + width * 0.2, y + 24);
    await page.mouse.up();
    await range.waitFor();
    await player.click();
    await range.waitFor({ state: "hidden" });
    const log = await page.locator("pre").textContent();
    if (log.split("select → req-1:user:0").length < 3) {
      throw new Error(mode + "：框选后重复点击没有再次触发定位");
    }
  }
  const box = await player.boundingBox();
  const nudge = async (pixels) => {
    await page.mouse.move(box.x + 2, box.y + 3);
    await page.mouse.down();
    await page.mouse.move(box.x + 2 + pixels, box.y + 3);
    await page.mouse.up();
  };
  await nudge(2);
  if (await range.count()) throw new Error("2px 抖动误触发了框选");
  await nudge(3);
  await range.waitFor();
  await canvas.click({ button: "right" });
  await range.waitFor({ state: "hidden" });
  await page.getByRole("checkbox", { name: /120s/ }).check();
  const error = page.locator('[data-step-id="req-4:error:0"]');
  await error.hover();
  await page.locator(".strip-tip-body.is-open").getByText("TIMEOUT").waitFor();
  await error.click();
  if ((await selected.getAttribute("data-step-id")) !== "req-4:error:0") {
    throw new Error("右端瞬时错误的悬停和点击目标不一致");
  }
}

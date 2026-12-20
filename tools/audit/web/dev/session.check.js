async (page) => {
  // HARNESS=session pnpm harness 后在 dev/session.html 运行：playwright-cli run-code "$(cat dev/session.check.js)"
  const head = page.locator(".audit-sess-head");
  const usage = head.getByRole("button", { name: "本会话用量" });
  if (!(await usage.isEnabled())) throw new Error("会话没有可用的用量入口");
  const ledger = page.locator(".audit-ledger");
  if (/\btok(?:ens?)?\b|费用|工具\/轮/i.test(await page.locator("body").innerText())) {
    throw new Error("会话或模型行仍显示用量统计");
  }
  if (!/失败/.test(await head.innerText()) || !/运行中/.test(await head.innerText())) {
    throw new Error("精简会话头后丢失异常或运行状态");
  }
  await head.getByRole("button", { name: "折叠全部" }).click();
  if (await ledger.locator(".audit-turn__body:not([inert]) .audit-row").count()) throw new Error("折叠后仍有步骤");
  await head.getByRole("button", { name: "展开全部" }).click();
  await ledger.locator(".audit-row--model").first().waitFor();
  const follow = head.getByRole("button", { name: "跟随尾部" });
  await follow.click();
  if (await follow.getAttribute("aria-pressed") !== "false") throw new Error("跟随未暂停");
  await follow.click();
}

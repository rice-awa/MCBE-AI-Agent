// 唯一的游戏模块。加载入口前不提供 eval、Host、__mc 或 __ctx 注入。
import assert from 'node:assert/strict';
import { pathToFileURL } from 'node:url';

const timers = new Map();
let next = 0;
export const system = {
  currentTick: 0,
  runInterval(callback, period) {
    timers.set(++next, { callback, period, start: this.currentTick });
    return next;
  },
  clearRun(id) { timers.delete(id); },
};
function advance(count) {
  for (let i = 0; i < count; ++i) {
    system.currentTick++;
    for (const { callback, period, start } of timers.values()) {
      if ((system.currentTick - start) % period === 0) callback();
    }
  }
}
function signal() {
  const listeners = new Set();
  return {
    subscribe(fn) { listeners.add(fn); return fn; },
    emit(event) { for (const fn of listeners) fn(event); },
  };
}
const blocks = new Map();
const dimension = {
  getBlock({ x, y, z }) {
    const key = `${x},${y},${z}`;
    return { typeId: blocks.get(key), setType: type => blocks.set(key, type) };
  },
};
const balls = () => [...blocks.keys()].filter(key => blocks.get(key) === 'minecraft:glowstone');
const titles = [];
const player = {
  name: 'Alice', location: { z: -3 }, sendMessage() {},
  onScreenDisplay: { setActionBar() {}, setTitle(text) { titles.push(text); } },
};
const itemUse = signal();
const playerInteractWithBlock = signal();
export const world = {
  afterEvents: { itemUse, playerInteractWithBlock },
  getDimension: () => dimension,
  getAllPlayers: () => [player],
};

// 入口反向导入此 mock 时，模块必须已完成初始化。
async function play() {
  await import(pathToFileURL(process.argv[2]));
  itemUse.emit({ source: player, itemStack: { typeId: 'minecraft:stick' } });
  advance(40);
  assert.equal(blocks.size, 0);
  assert.equal(timers.size, 0);
  const diamond = { typeId: 'minecraft:diamond' };
  for (let round = 1; round <= 2; ++round) {
    if (round === 1) itemUse.emit({ source: player, itemStack: diamond });
    playerInteractWithBlock.emit({ player, beforeItemStack: diamond });
    assert.equal(timers.size, 1);
    assert.deepEqual(balls(), ['2,-61,2']);
    advance(20);
    assert.deepEqual(balls(), ['0,-61,4']);
    // 站在边缘漏接五次，让真实计分分支调用 stopGame。
    advance(400);
    assert.equal(titles.length, round);
    assert.match(titles.at(-1), /电脑赢了/);
    assert.deepEqual(balls(), []);
    assert.equal(timers.size, 0);
  }
}
setImmediate(play);

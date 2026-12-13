import { ctx } from "@minecraft/agent";
import { Player, system, world } from "@minecraft/server";
import {
  AI_PADDLE_X,
  BLOCK_AI,
  BLOCK_BALL,
  BLOCK_PLAYER,
  CX,
  CZ,
  FLOOR_Y,
  PLAYER_PADDLE_X,
  Z_HI,
  Z_LO,
  clearCell,
  ensureCourt,
  paint,
} from "./court";

const TICK = 4; // 球的节拍，越小越快
const WIN_SCORE = 5;
const PADDLE_HALF = 1; // 球拍占 3 格
const AI_EVERY = 2; // 电脑每两拍动一次，方便打赢
const SERVE_PAUSE = 3; // 得分后停几拍再发球
const LOOP_KEY = "pong-run";

type Score = "player" | "ai";

const state = {
  running: false,
  owner: "",
  ballX: CX,
  ballZ: CZ,
  vx: -1,
  vz: 1,
  paddleZ: CZ,
  aiZ: CZ,
  scoreP: 0,
  scoreA: 0,
  pause: 0,
  beat: 0,
};

function clamp(value: number, lo: number, hi: number): number {
  if (value < lo) {
    return lo;
  }
  if (value > hi) {
    return hi;
  }
  return value;
}

function dim() {
  return world.getDimension("overworld");
}

function owner(): Player | undefined {
  return state.owner ? world.getPlayer(state.owner) : undefined;
}

function drawPaddle(x: number, fromZ: number, toZ: number, typeId: string): void {
  const d = dim();
  for (const offset of [-PADDLE_HALF, 0, PADDLE_HALF]) {
    clearCell(d, x, fromZ + offset);
  }
  for (const offset of [-PADDLE_HALF, 0, PADDLE_HALF]) {
    paint(d, x, toZ + offset, typeId);
  }
}

function movePaddle(x: number, targetZ: number, typeId: string, current: number): number {
  const next = clamp(targetZ, Z_LO, Z_HI);
  if (next !== current) {
    drawPaddle(x, current, next, typeId);
  }
  return next;
}

function showScore(player: Player): void {
  player.onScreenDisplay.setActionBar("你 " + state.scoreP + " : " + state.scoreA + " 电脑");
}

function serve(direction: number): void {
  const d = dim();
  clearCell(d, state.ballX, state.ballZ);
  state.ballX = CX;
  state.ballZ = CZ;
  state.vx = direction;
  state.vz = 1;
  state.pause = SERVE_PAUSE;
  paint(d, state.ballX, state.ballZ, BLOCK_BALL);
}

function cleanPieces(): void {
  const d = dim();
  clearCell(d, state.ballX, state.ballZ);
  for (const offset of [-PADDLE_HALF, 0, PADDLE_HALF]) {
    clearCell(d, PLAYER_PADDLE_X, state.paddleZ + offset);
    clearCell(d, AI_PADDLE_X, state.aiZ + offset);
  }
}

let intervalHandle: number | undefined;

function stopLoop(): void {
  try {
    ctx.stop(LOOP_KEY);
  } catch (err) {
    // ctx 调度没有这个 key 时忽略
  }
  if (intervalHandle !== undefined) {
    try {
      system.clearRun(intervalHandle);
    } catch (err) {
      intervalHandle = undefined;
    }
    intervalHandle = undefined;
  }
}

function startLoop(): string {
  try {
    ctx.every(LOOP_KEY, TICK, stepGuarded);
    return "ctx.every";
  } catch (err) {
    const text = err instanceof Error ? err.message : String(err);
    try {
      intervalHandle = system.runInterval(stepGuarded, TICK);
      return "runInterval (ctx.every 失败: " + text + ")";
    } catch (err2) {
      reportError("启动", err2);
      return "FAILED: " + text;
    }
  }
}

function stopGame(headline: string, detail: string): void {
  const player = owner();
  state.running = false;
  stopLoop();
  cleanPieces();
  if (player) {
    player.onScreenDisplay.setTitle(headline, { subtitle: detail, fadeInDuration: 5, stayDuration: 40, fadeOutDuration: 10 });
    player.sendMessage("§e" + headline + " " + detail);
  }
}

function scorePoint(who: Score): void {
  const player = owner();
  if (who === "player") {
    state.scoreP += 1;
  } else {
    state.scoreA += 1;
  }
  if (player) {
    showScore(player);
  }
  if (state.scoreP >= WIN_SCORE) {
    stopGame("§a你赢了！", "§f比分 " + state.scoreP + " : " + state.scoreA);
    return;
  }
  if (state.scoreA >= WIN_SCORE) {
    stopGame("§c电脑赢了", "§f比分 " + state.scoreP + " : " + state.scoreA);
    return;
  }
  // 球飞向刚丢分的一边，让玩家能接到
  serve(who === "player" ? 1 : -1);
}

/** 报错就直接写进玩家聊天栏，方便排查。 */
export let lastError = "";

function reportError(where: string, err: unknown): void {
  const text = err instanceof Error ? err.message : String(err);
  lastError = where + ": " + text;
  const player = owner();
  if (player) {
    player.sendMessage("§c[乒乓球] " + where + " 出错: " + text);
  }
}

function stepGuarded(): void {
  try {
    step();
  } catch (err) {
    reportError("循环", err);
    stopGame("§c游戏中断", "§f脚本出错");
  }
}

function step(): void {
  if (!state.running) {
    stopLoop();
    return;
  }
  const player = owner();
  if (!player) {
    stopGame("§c游戏结束", "§f玩家已离线");
    return;
  }
  state.beat += 1;

  // 你的球拍：跟着你的 Z 坐标走
  state.paddleZ = movePaddle(PLAYER_PADDLE_X, Math.round(player.location.z), BLOCK_PLAYER, state.paddleZ);

  // 电脑球拍：球过半场才追，并且每两拍动一次
  const ballComing = state.vx > 0 && state.ballX >= CX;
  if (ballComing && state.beat % AI_EVERY === 0) {
    const target = state.aiZ + Math.sign(state.ballZ - state.aiZ);
    state.aiZ = movePaddle(AI_PADDLE_X, target, BLOCK_AI, state.aiZ);
  }

  if (state.pause > 0) {
    state.pause -= 1;
    return;
  }

  let nx = state.ballX + state.vx;
  let nz = state.ballZ + state.vz;

  // 上下墙反弹
  if (state.vz !== 0 && (nz < Z_LO || nz > Z_HI)) {
    state.vz = -state.vz;
    nz = state.ballZ + state.vz;
    if (nz < Z_LO || nz > Z_HI) {
      nz = state.ballZ;
    }
  }

  // 你的这一侧
  if (state.vx < 0 && nx <= PLAYER_PADDLE_X) {
    if (Math.abs(nz - state.paddleZ) <= PADDLE_HALF) {
      nx = PLAYER_PADDLE_X;
      state.vx = 1;
      if (nz === state.paddleZ) {
        state.vz = state.vz === 0 ? 1 : -state.vz;
      } else {
        state.vz = nz > state.paddleZ ? 1 : -1;
      }
    } else {
      clearCell(dim(), state.ballX, state.ballZ);
      scorePoint("ai");
      return;
    }
  }

  // 电脑这一侧
  if (state.vx > 0 && nx >= AI_PADDLE_X) {
    if (Math.abs(nz - state.aiZ) <= PADDLE_HALF) {
      nx = AI_PADDLE_X;
      state.vx = -1;
      if (nz === state.aiZ) {
        state.vz = state.vz === 0 ? 1 : -state.vz;
      } else {
        state.vz = nz > state.aiZ ? 1 : -1;
      }
    } else {
      clearCell(dim(), state.ballX, state.ballZ);
      scorePoint("player");
      return;
    }
  }

  const d = dim();
  clearCell(d, state.ballX, state.ballZ);
  state.ballX = nx;
  state.ballZ = nz;
  paint(d, state.ballX, state.ballZ, BLOCK_BALL);
}

export function isRunning(): boolean {
  return state.running;
}

/** 铺好球场并开一局。返回铺了多少块。 */
export function startGame(player: Player): number {
  const d = dim();
  const repaired = ensureCourt(d);

  if (state.running) {
    cleanPieces();
  }

  state.running = true;
  state.owner = player.name;
  state.scoreP = 0;
  state.scoreA = 0;
  state.beat = 0;
  state.pause = SERVE_PAUSE;
  state.ballX = CX;
  state.ballZ = CZ;
  state.paddleZ = clamp(Math.round(player.location.z), Z_LO, Z_HI);
  state.aiZ = CZ;

  drawPaddle(PLAYER_PADDLE_X, state.paddleZ, state.paddleZ, BLOCK_PLAYER);
  drawPaddle(AI_PADDLE_X, state.aiZ, state.aiZ, BLOCK_AI);
  paint(d, CX, CZ, BLOCK_BALL);
  state.vx = -1;
  state.vz = 1;

  if (player) {
    showScore(player);
  }
  const mode = startLoop();
  if (player) {
    player.sendMessage("§7循环启动方式: " + mode);
  }
  return repaired;
}

export function courtInfo() {
  return { ballX: state.ballX, ballZ: state.ballZ, scoreP: state.scoreP, scoreA: state.scoreA, floorY: FLOOR_Y };
}

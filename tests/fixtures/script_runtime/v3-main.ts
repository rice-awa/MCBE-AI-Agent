import { Player, system, world } from "@minecraft/server";
import { startGame } from "./pong";
import { FLOOR_Y } from "./court";

const DIAMOND = "minecraft:diamond";
const GUARD_TICKS = 20;
let lastStartTick = -100;

function isDiamond(typeId: string | undefined): boolean {
  return typeId === DIAMOND;
}

/** 手拿钻石右键就开始一局：同一个动作只开一次。 */
function tryStart(player: Player): void {
  const now = system.currentTick;
  if (now - lastStartTick < GUARD_TICKS) {
    return;
  }
  lastStartTick = now;

  try {
    const repaired = startGame(player);
    player.sendMessage("§a乒乓球开始！你在场地旁边左右（南北）移动，球拍就跟着你走。");
    player.sendMessage("§7先到 5 分获胜。场地铺在 Y=" + FLOOR_Y + " 这一层，飞起来往下看最清楚。");
    if (repaired > 0) {
      player.sendMessage("§7球场补了 " + repaired + " 块方块。");
    }
  } catch (err) {
    const text = err instanceof Error ? err.message : String(err);
    player.sendMessage("§c[乒乓球] 开局出错: " + text);
  }
}

// 触发一：空手右键 / 对着空中用钻石
world.afterEvents.itemUse.subscribe((event) => {
  if (!isDiamond(event.itemStack?.typeId)) {
    return;
  }
  const player = event.source;
  if (player) {
    tryStart(player);
  }
});

// 触发二：手拿钻石右键点到场地的方块
world.afterEvents.playerInteractWithBlock.subscribe((event) => {
  const held = event.beforeItemStack ?? event.itemStack;
  if (!isDiamond(held?.typeId)) {
    return;
  }
  const player = event.player;
  if (player) {
    tryStart(player);
  }
});

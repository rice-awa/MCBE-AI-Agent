import { system, world } from "@minecraft/server";
import { startGame } from "./pong";
import { FLOOR_Y } from "./court";

const DIAMOND = "minecraft:diamond";
let lastStartTick = -100;

// 拿着钻石右键 = 开一局
world.afterEvents.itemUse.subscribe((event) => {
  const item = event.itemStack;
  if (!item || item.typeId !== DIAMOND) {
    return;
  }
  const player = event.source;
  if (!player) {
    return;
  }
  const now = system.currentTick;
  if (now - lastStartTick < 5) {
    return; // 防止一次点击触发两遍
  }
  lastStartTick = now;

  const repaired = startGame(player);
  player.sendMessage("§a乒乓球开始！你在场地旁边左右（南北）移动，球拍就会跟着走。");
  player.sendMessage("§7先到 5 分获胜。场地铺在 Y=" + FLOOR_Y + "，飞起来往下看更清楚。");
  if (repaired > 0) {
    player.sendMessage("§7球场补了 " + repaired + " 块方块。");
  }
});

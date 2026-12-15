import { Dimension } from "@minecraft/server";

/** 球场中心（方块坐标）与层高；整块球场铺在 Y = FLOOR_Y 这一层。 */
export const CX = 2;
export const CZ = 2;
export const FLOOR_Y = -61;

export const HALF_X = 11;
export const HALF_Z = 6;

export const X_MIN = CX - HALF_X; // -9
export const X_MAX = CX + HALF_X; // 13
export const Z_MIN = CZ - HALF_Z; // -4
export const Z_MAX = CZ + HALF_Z; // 8

/** 球拍所在的列：贴着左右边框内侧。 */
export const PLAYER_PADDLE_X = X_MIN + 1; // -8
export const AI_PADDLE_X = X_MAX - 1; // 12

/** 球在 Z 轴上的活动范围。 */
export const Z_LO = Z_MIN + 1;
export const Z_HI = Z_MAX - 1;

export const BLOCK_FLOOR = "minecraft:black_concrete";
export const BLOCK_BORDER = "minecraft:gray_concrete";
export const BLOCK_CENTER = "minecraft:white_concrete";
export const BLOCK_PLAYER = "minecraft:lime_concrete";
export const BLOCK_AI = "minecraft:red_concrete";
export const BLOCK_BALL = "minecraft:glowstone";

export const COURT_XS = Array.from({ length: X_MAX - X_MIN + 1 }, (_v, i) => X_MIN + i);
export const COURT_ZS = Array.from({ length: Z_MAX - Z_MIN + 1 }, (_v, i) => Z_MIN + i);

/** 某个格子该是什么底色（边框 / 中线 / 台面）。 */
export function floorType(x: number, z: number): string {
  if (x === X_MIN || x === X_MAX || z === Z_MIN || z === Z_MAX) {
    return BLOCK_BORDER;
  }
  if (x === CX) {
    return BLOCK_CENTER;
  }
  return BLOCK_FLOOR;
}

export function paint(dimension: Dimension, x: number, z: number, typeId: string): void {
  const block = dimension.getBlock({ x, y: FLOOR_Y, z });
  if (block && block.typeId !== typeId) {
    block.setType(typeId);
  }
}

/** 把球或球拍走过的格子还原成台面。 */
export function clearCell(dimension: Dimension, x: number, z: number): void {
  paint(dimension, x, z, floorType(x, z));
}

/** 尽量少写方块地把球场铺好（已经正确就不动）。 */
export function ensureCourt(dimension: Dimension): number {
  let fixed = 0;
  for (const x of COURT_XS) {
    for (const z of COURT_ZS) {
      const want = floorType(x, z);
      const block = dimension.getBlock({ x, y: FLOOR_Y, z });
      if (!block || block.typeId === want) {
        continue;
      }
      block.setType(want);
      fixed += 1;
    }
  }
  return fixed;
}

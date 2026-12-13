const dim = world.getDimension("overworld");
const start = { x: -40, y: -61, z: -40 };
dim.getBlock(start).setType("minecraft:red_concrete");
let beat = 0;
ctx.every("probe-move", 2, () => {
  beat += 1;
  const b = dim.getBlock({ x: start.x, y: start.y, z: start.z + beat });
  const old = dim.getBlock({ x: start.x, y: start.y, z: start.z + beat - 1 });
  if (old) old.setType("minecraft:grass_block");
  if (b) b.setType("minecraft:red_concrete");
  if (beat >= 8) {
    ctx.stop("probe-move");
    const last = dim.getBlock({ x: start.x, y: start.y, z: start.z + beat });
    if (last) last.setType("minecraft:grass_block");
  }
});
return { registered: true, markerFrom: start, tick: system.currentTick };
# 基岩版方块 ID 与状态

- 基岩版没有 `minecraft:oak_door` / `minecraft:oak_trapdoor`，那是 Java 版 ID。橡木门与橡木活板门沿用 1.13 之前的旧名：`minecraft:wooden_door`（Oak Door，ID 64）与 `minecraft:trapdoor`（Oak Trapdoor，ID 96）。
- 其他木种用现代名（`spruce_door`、`dark_oak_door` …）；`oak_planks` / `oak_log` / `oak_stairs` / `stone` 两版一致。
- 命令层与 Script API 层同样成立：`@minecraft/vanilla-data` 的 `MinecraftBlockTypes` 枚举里只有 `WoodenDoor` / `Trapdoor`，没有 `OakDoor` / `OakTrapdoor`。
- 门的状态名用 `minecraft:cardinal_direction`（north/south/east/west）、`upper_block_bit`、`open_bit`、`door_hinge_bit`；命令语法是 `["state":value]`，不是 Java 的 `[facing=south,half=lower]`。
- 只要出现 `oak_door` / `oak_trapdoor`，即为基岩版事实错误。

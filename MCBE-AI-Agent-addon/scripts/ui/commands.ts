const UI_TRIGGER_ITEM = "minecraft:command_block";

export function isUiTriggerItem(typeId: string | undefined): boolean {
  return typeId === UI_TRIGGER_ITEM;
}

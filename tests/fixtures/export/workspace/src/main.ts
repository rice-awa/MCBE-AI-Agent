import { world } from "@minecraft/server";
import { greet } from "./util";

export function main(): void {
  world.sendMessage(greet("world"));
}

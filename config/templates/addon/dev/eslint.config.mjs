import minecraftLinting from "eslint-plugin-minecraft-linting";
import tseslint from "typescript-eslint";

export default [
  {
    files: ["scripts/**/*.ts"],
    plugins: { minecraft: minecraftLinting },
    languageOptions: { parser: tseslint.parser },
    rules: { "minecraft/avoid-unnecessary-command": "error" },
  },
];

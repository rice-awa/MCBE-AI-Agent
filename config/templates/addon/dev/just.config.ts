import { argv, parallel, series, task } from "just-scripts";
import {
  BundleTaskParameters,
  CopyTaskParameters,
  postProcessOutputFiles,
  cleanTask,
  cleanCollateralTask,
  copyTask,
  coreLint,
  DEFAULT_CLEAN_DIRECTORIES,
  getOrThrowFromProcess,
  mcaddonTask,
  setupEnvironment,
  STANDARD_CLEAN_PATHS,
  watchTask,
  ZipTaskParameters,
} from "@minecraft/core-build-tasks";
import path from "path";
import fs from "fs";

setupEnvironment(path.resolve(__dirname, ".env"));
const projectName = getOrThrowFromProcess("PROJECT_NAME");
const isProduction = argv()["production"];

const bundleOptions: BundleTaskParameters = {
  entryPoint: path.join(__dirname, "{{ENTRY_PATH}}"),
  external: ["@minecraft/server", "@minecraft/server-ui"],
  outfile: path.resolve(__dirname, "./dist/scripts/main.js"),
  minifyWhitespace: false,
  sourcemap: "external",
  outputSourcemapPath: path.resolve(__dirname, "./dist/debug"),
  dropLabels: isProduction ? ["dev"] : undefined,
};

const copyOptions: CopyTaskParameters = {
  copyToBehaviorPacks: [`./behavior_packs/${projectName}`],
  copyToScripts: ["./dist/scripts"],
  copyToResourcePacks: [`./resource_packs/${projectName}`],
};

const archiveOptions: ZipTaskParameters = {
  ...copyOptions,
  outputFile: `./dist/packages/${projectName}.mcaddon`,
};

task("lint", coreLint(["scripts/**/*.ts"], argv().fix));
task("typescript", async () => {
  const ts = require("typescript");
  const { attachResolver } = require("./resolution.cjs");
  const config = ts.parseJsonConfigFileContent(require("./tsconfig.json"), ts.sys, __dirname);
  const host = ts.createCompilerHost(config.options);
  attachResolver(ts, host, config.options, __dirname.replaceAll("\\", "/") + "/scripts/");
  const program = ts.createProgram(config.fileNames, config.options, host);
  const errors = [...config.errors, ...ts.getPreEmitDiagnostics(program)];
  if (errors.length) throw new Error(ts.formatDiagnostics(errors, host));
});
task("bundle", async () => {
  // bundleTask 不透传 ignoreAnnotations；保留官方的 Source Map 处理。
  const esbuild = require(require.resolve("esbuild", {
    paths: [__dirname, require.resolve("@minecraft/core-build-tasks")],
  }));
  const { entryPoint, outputSourcemapPath, ...options } = bundleOptions;
  const result = esbuild.buildSync({
    ...options,
    entryPoints: [entryPoint],
    bundle: true,
    format: "esm",
    platform: "neutral",
    target: "es2022",
    ignoreAnnotations: true,
    write: false,
  });
  const output = postProcessOutputFiles(bundleOptions, result);
  if (!output) throw new Error("未生成脚本。");
  for (const [file, content] of Object.entries(output.generatedFiles)) {
    fs.mkdirSync(path.dirname(file), { recursive: true });
    fs.writeFileSync(file, content);
  }
});
task("build", series("typescript", "bundle"));
task("clean-local", cleanTask(DEFAULT_CLEAN_DIRECTORIES));
task("clean-collateral", cleanCollateralTask(STANDARD_CLEAN_PATHS));
task("clean", parallel("clean-local", "clean-collateral"));
task("copyArtifacts", copyTask(copyOptions));
task("package", series("clean-collateral", "copyArtifacts"));
task(
  "local-deploy",
  watchTask(
    [
      "scripts/**/*.ts",
      "behavior_packs/**/*.{json,lang,png}",
      "resource_packs/**/*.{json,lang,png}",
    ],
    series("clean-local", "build", "package"),
  ),
);
task("createMcaddonFile", mcaddonTask(archiveOptions));
task("mcaddon", series("clean-local", "build", "createMcaddonFile"));

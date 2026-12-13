import { argv, parallel, series, task, tscTask } from "just-scripts";
import {
  BundleTaskParameters,
  CopyTaskParameters,
  bundleTask,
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
task("typescript", tscTask());
task("bundle", bundleTask(bundleOptions));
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

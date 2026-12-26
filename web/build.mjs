import { build } from "esbuild";
import { Resvg } from "@resvg/resvg-js";
import { readFile, writeFile, cp, mkdir, rename, rm } from "node:fs/promises";
import { createHash } from "node:crypto";
const out = "build";
await mkdir(out, { recursive: true });
const bundle = await build({
  entryPoints: { desk: "src/index.tsx" },
  outdir: out,
  loader: { ".woff2": "file" },
  assetNames: "[name]-[hash]",
  bundle: true,
  minify: true,
  format: "esm",
  target: "es2022",
  legalComments: "external",
  metafile: true,
});
await cp("public", out, { recursive: true });
await cp("index.html", out + "/index.html");
const icon = await readFile("public/icon.svg");
for (const width of [192, 512]) {
  const raster = new Resvg(icon, {
    fitTo: { mode: "width", value: width },
  }).render();
  await writeFile(out + "/icon-" + width + ".png", raster.asPng());
}
let licenses = "";
for (const name of [
  "react",
  "react-dom",
  "scheduler",
  "lucide-react",
  "@fontsource-variable/golos-text",
]) {
  licenses +=
    name +
    "\n" +
    (await readFile("node_modules/" + name + "/LICENSE", "utf8")) +
    "\n";
}
await writeFile(out + "/notices.txt", licenses);
const assets = Object.keys(bundle.metafile.outputs).map((file) =>
  file.slice(out.length),
);
const files = [
  "/",
  "/index.html",
  "/manifest.webmanifest",
  "/icon.svg",
  "/icon-192.png",
  "/icon-512.png",
  "/notices.txt",
  ...assets,
];
const hash = createHash("sha256");
const worker = await readFile("public/sw.js", "utf8");
hash.update(worker);
for (const name of files.slice(1)) hash.update(await readFile(out + name));
const version = "ds-shell-" + hash.digest("hex").slice(0, 20);
await writeFile(
  out + "/sw.js",
  worker
    .replace("self.__DS_SHELL__", JSON.stringify(files))
    .replace("self.__DS_CACHE__", JSON.stringify(version)),
);
await rm("dist", { recursive: true, force: true });
await rename(out, "dist");
console.log(version, files.length);

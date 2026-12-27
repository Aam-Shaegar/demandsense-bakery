import { parse } from "@babel/parser";
import { readFile, readdir } from "node:fs/promises";
import { text } from "node:stream/consumers";

function inspect(file, body) {
  try {
    const bad = file.endsWith(".css")
      ? body.replace(/"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'/g, "").includes("/*")
      : parse(body, { sourceType: "module", plugins: ["typescript", "jsx"] })
          .comments.length;
    if (bad) throw new Error();
  } catch {
    console.error(file + " содержит комментарии или неверную конструкцию");
    process.exitCode = 1;
  }
}
if (process.argv.includes("--objects")) {
  for (const [file, body] of JSON.parse(await text(process.stdin)))
    inspect(file, body);
} else {
  for (const folder of ["src", "public", "tests", "."]) {
    for (const path of await readdir(folder, { recursive: folder !== "." })) {
      if (!/\.(js|mjs|ts|tsx|css)$/.test(path)) continue;
      const file = folder + "/" + path;
      inspect(file, await readFile(file, "utf8"));
    }
  }
}

import { parse } from "@babel/parser";
import { readFile, readdir } from "node:fs/promises";
for (const folder of ["src", "public", "tests", "."]) {
  for (const path of await readdir(folder, { recursive: folder !== "." })) {
    if (!/\.(js|mjs|ts|tsx|css)$/.test(path)) continue;
    const file = folder + "/" + path;
    const text = await readFile(file, "utf8");
    const bad = path.endsWith(".css")
      ? text.includes("/*")
      : parse(text, { sourceType: "module", plugins: ["typescript", "jsx"] })
          .comments.length;
    if (bad) throw new Error(file + " содержит комментарии");
  }
}

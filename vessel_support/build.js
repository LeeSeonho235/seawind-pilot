#!/usr/bin/env node
/*
 * vessel_support/index.template.html + engine.js + config.js + data/ph_table_thr10.json을
 * 하나의 오프라인 index.html로 인라인한다. 외부 CDN 없음, node 내장 fs만 사용(설치 불필요).
 * 실행: node vessel_support/build.js
 */
const fs = require("fs");
const path = require("path");

const DIR = __dirname;
const template = fs.readFileSync(path.join(DIR, "index.template.html"), "utf8");
const engineJs = fs.readFileSync(path.join(DIR, "engine.js"), "utf8");
const configJs = fs.readFileSync(path.join(DIR, "config.js"), "utf8");
const phTableJson = fs.readFileSync(path.join(DIR, "..", "data", "ph_table_thr10.json"), "utf8");

let out = template
  .replace("/*__ENGINE_JS__*/", engineJs)
  .replace("/*__CONFIG_JS__*/", configJs)
  .replace("/*__PH_TABLE_JSON__*/", phTableJson.trim());

const outPath = path.join(DIR, "index.html");
fs.writeFileSync(outPath, out, "utf8");
console.log(`saved -> ${outPath} (${out.length} bytes)`);

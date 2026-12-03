const {createHash} = require("node:crypto");
const {readFileSync} = require("node:fs");
const {join} = require("node:path");

process.chdir(join(__dirname, ".."));
const {firstRunReceipt} = require("../tests/local_voice_client.cjs");

async function main() {
  const receipt = await firstRunReceipt();
  const sources = ["clients/local/voice.js", "tests/local_voice_client.cjs", "scripts/local_voice_receipt.cjs"];
  receipt.source_sha256 = Object.fromEntries(sources.map(path => [path,
    createHash("sha256").update(readFileSync(path)).digest("hex"),
  ]));
  process.stdout.write(JSON.stringify(receipt, null, 2) + "\n");
}

main().catch(error => {
  console.error(error);
  process.exitCode = 1;
});

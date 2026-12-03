// Bridge for src/tests/test_license_cloud.py: reads one JSON command on
// stdin, runs it through the Worker's license code, prints JSON.
import * as L from "../src/license.js";

const input = JSON.parse(await new Promise((resolve) => {
  let s = "";
  process.stdin.on("data", (d) => (s += d));
  process.stdin.on("end", () => resolve(s));
}));

async function run(cmd) {
  try {
    if (cmd.op === "issue") {
      const key = await L.importPrivateKey(cmd.pem);
      const { document, machineName } = await L.issueLicense(key, cmd.opts);
      return { document, text: L.licenseFileText(document), machine_name: machineName, filename: L.licenseFilename(document.payload.customer) };
    }
    if (cmd.op === "verify") {
      const key = await L.publicKeyOf(await L.importPrivateKey(cmd.pem));
      return { ok: await L.verifySignature(cmd.document.payload, cmd.document.signature, key) };
    }
    if (cmd.op === "fingerprint_from_text") return { fingerprint: await L.fingerprintFromText(cmd.text) };
    if (cmd.op === "canonical") return { text: L.canonicalJson(cmd.value) };
    if (cmd.op === "key_fingerprint") {
      return { fingerprint: await L.publicKeyFingerprint(await L.publicKeyOf(await L.importPrivateKey(cmd.pem))) };
    }
    if (cmd.op === "filename") return { filename: L.licenseFilename(cmd.customer) };
    return { error: "unknown op" };
  } catch (e) {
    return { error: e.message, input_error: e instanceof L.InputError };
  }
}

const out = Array.isArray(input) ? await Promise.all(input.map(run)) : await run(input);
process.stdout.write(JSON.stringify(out));

// Only the pinned Web backend can attest provider metadata. A named user key
// alone cannot assert a profile binding, even when the actor is an admin.
export async function resolveApproved(env, row, body, challenge) {
  const key = env.WEB_ONBOARDING_PROOF_KEY;
  const proof = body.proof;
  if (typeof key !== "string" || key.length < 32 || typeof proof?.message !== "string" ||
      proof.message.length > 2048 || !/^[a-f0-9]{64}$/.test(proof.signature)) return null;
  const bytes = new TextEncoder();
  const verifier = await crypto.subtle.importKey("raw",bytes.encode(key),
    {name:"HMAC",hash:"SHA-256"},false,["verify"]);
  const signature = Uint8Array.from(proof.signature.match(/../g), h => parseInt(h,16));
  if (!await crypto.subtle.verify("HMAC",verifier,signature,bytes.encode(proof.message))) return null;
  const data = JSON.parse(proof.message);
  if (data.challenge !== challenge || data.action !== body.action ||
      data.ref !== (body.ref ?? "") || !Number.isSafeInteger(data.at) ||
      data.at > Date.now() + 5000 || Date.now() - data.at > 60000 ||
      typeof data.workspace_id !== "string" || !/^[a-z0-9_-]{1,128}$/.test(data.workspace_id) ||
      !["A","B"].includes(data.instance) || typeof data.name !== "string" ||
      data.name.split(/\s/)[0].toLowerCase() !== row.account_name.toLowerCase()) return null;
  return {...row,workspace_id:data.workspace_id,workspace:data.workspace,multilogin_instance:data.instance,
    account_name:data.name,profile_id:data.profile_id,folder_id:data.folder_id};
}

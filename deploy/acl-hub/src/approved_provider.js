// A trusted operator supplies the exact account key and buyer, never provider IDs.
// Each instance uses a dedicated, workspace-scoped metadata connection.
async function metadata(path, token, payload) {
  const response = await fetch("https://api.multilogin.com" + path, {
    method: payload ? "POST" : "GET", redirect: "error",
    signal: AbortSignal.timeout(10000),
    headers: {Authorization: "Bearer " + token, Accept: "application/json",
      "Content-Type": "application/json"},
    body: payload ? JSON.stringify(payload) : undefined,
  });
  if (response.status !== 200) throw new Error("Provider unavailable");
  return (await response.json()).data;
}

export async function resolveApproved(env, row) {
  const slot = row.multilogin_instance;
  const token = env["WEB_MLX_READ_" + slot];
  const workspace = env["WEB_MLX_WORKSPACE_" + slot];
  if (!token || !workspace || workspace !== row.workspace ||
      !/^[A-Za-z0-9_-]{2,100}$/.test(row.account_name))
    throw new Error("Provider configuration");
  const key = row.account_name.toLowerCase();
  const result = await metadata("/profile/search", token,
    {search_text:row.account_name, limit:100, offset:0});
  const profiles = Array.isArray(result) ? result : result?.profiles ?? result?.items ?? result?.list;
  if (!Array.isArray(profiles) || profiles.length >= 100 ||
      Number(result?.total ?? profiles.length) > profiles.length)
    throw new Error("Incomplete provider response");
  const matches = profiles.filter(p => (p.name || p.profile_name).trim().split(/\s/)[0].toLowerCase() === key);
  if (!matches.length) return null;
  if (matches.length !== 1) throw new Error("Ambiguous provider result");
  const profile = matches[0];
  const folder = profile.folder_id || profile.folderID;
  const data = await metadata("/workspace/folders", token);
  const folders = Array.isArray(data) ? data : data?.folders;
  if (!folder || !Array.isArray(folders) ||
      folders.filter(f => (f.folderID || f.folder_id || f.id) === folder).length !== 1)
    throw new Error("Invalid folder");
  return {...row, account_name:profile.name || profile.profile_name, folder_id:folder,
    profile_id:profile.profile_id || profile.uuid || profile.id};
}

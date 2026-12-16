async function vault(mode, input, pass) {
  const enc = new TextEncoder();
  const pack = a => btoa(Array.from(new Uint8Array(a), x => String.fromCharCode(x)).join(''));
  const unpack = s => Uint8Array.from(atob(s), c => c.charCodeAt(0));
  const seal = mode === 'seal';
  if (!seal && input.version !== 1) throw Error('格式錯誤');
  const salt = seal ? crypto.getRandomValues(new Uint8Array(16)) : unpack(input.salt);
  const iv = seal ? crypto.getRandomValues(new Uint8Array(12)) : unpack(input.iv);
  const base = await crypto.subtle.importKey('raw',enc.encode(pass),'PBKDF2',false,['deriveKey']);
  const key = await crypto.subtle.deriveKey({name:'PBKDF2',hash:'SHA-256',iterations:600000,salt},base,
    {name:'AES-GCM',length:256},false,['encrypt','decrypt']);
  const alg = {name:'AES-GCM',iv};
  if (seal) return {version:1,salt:pack(salt),iv:pack(iv),body:pack(await crypto.subtle.encrypt(alg,key,enc.encode(JSON.stringify(input))))};
  return JSON.parse(new TextDecoder().decode(await crypto.subtle.decrypt(alg,key,unpack(input.body))));
}
if (typeof module !== 'undefined') module.exports = vault;

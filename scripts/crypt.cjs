const fs = require('node:fs');
const vault = require('../site/vault.js');
async function run() {
  const [mode,from,to] = process.argv.slice(2);
  const pass = process.env.VIEW_PASSWORD;
  if (!pass || pass.length < 20) throw Error('VIEW_PASSWORD 至少 20 字元');
  const input = JSON.parse(fs.readFileSync(from,'utf8'));
  const result = await vault(mode,input,pass);
  const plain = mode === 'seal' ? input : result;
  if (plain.groupName !== '資推組平板' || !plain.devices?.length) throw Error('群組資料不符');
  fs.writeFileSync(to,JSON.stringify(result),{mode:0o600});
}
run().catch(()=>{console.error('請確認查看密碼、來源格式及群組。已停止發布。');process.exitCode=1});

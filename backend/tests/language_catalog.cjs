const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const root=path.resolve(__dirname,'../app/static');
const messages=JSON.parse(fs.readFileSync(path.join(root,'js/language-en.json'),'utf8'));
const han=/[\u3400-\u9fff]/;
const keys=str=>(str.match(/\{\d+\}/g)||[]).sort();
const {$formats,...labels}=messages;
const missing=new Set();
// A translated prompt must keep every interpolated date, name and count.
for(const [key,value] of Object.entries({...labels,...$formats})){
  assert.equal(typeof value,'string',key);
  assert(value.trim()&&!han.test(value),'Expected English: '+key);
  assert.deepEqual(keys(key),keys(value),'Variables changed: '+key);
}
// Check unambiguous static markup. Concatenated messages and rendered
// business data are exercised in language_ui.cjs.
const scan=(file,source)=>{
  // Literal prompts also occur in branches that require an API failure,
  // an expired session or invalid input to exercise in a browser.
  for(const m of source.matchAll(/\b(?:toast|noticeModal|confirmModal|promptModal|selectModal|formModal|recapConfirm|weekConfirm|setUiValidity|Error|say|check|status|note|fail|showError|showToast|error|warn|alert)\((?:[^,\n]{1,95},\s*){0,1}(['"\x60])([^'"\x60\n]{1,240}?)\1/g)){
    const key=m[2].trim();
    if(han.test(key)&&!/[<>{}$=\\]/.test(key)&&!Object.hasOwn(labels,key))missing.add(file+' — '+key);
  }
  for(const m of source.matchAll(/(?:placeholder|aria-label|aria-description|title|data-label|alt)="([^"\n<>\x60$\\]+)"|<(?:button|label|th|legend|summary|option|h[1-6]|dt|strong|small|span|p)(?:\s[^<>]*?)?>([^<>\x60$\\\n]{1,400})<\//g)){
    const key=(m[1]||m[2]).trim();
    if(!key.includes("'")&&han.test(key)&&key!=='简体中文'&&!Object.hasOwn(labels,key))missing.add(file+' — '+key);
  }
};
for(const dir of ['js','recap']){
  for(const file of fs.readdirSync(path.join(root,dir),{recursive:true})){
    if(!file.endsWith('.js')||file==='language.js')continue;
    scan(file,fs.readFileSync(path.join(root,dir,file),'utf8'));
  }
}
for(const f of ['index.html','login.html','rotation-board.html','rotation-screen.html','../recap.html'])scan(f,fs.readFileSync(path.join(root,f),'utf8'));
assert.deepEqual([...missing],[],'Missing English UI labels');
console.log('PASS English catalog',Object.keys(labels).length,'labels,',Object.keys($formats).length,'templates');

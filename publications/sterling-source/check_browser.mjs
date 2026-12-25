// Run against the generated local HTML, with all network requests disabled.
import assert from "node:assert/strict";
import fs from "node:fs/promises";
import path from "node:path";
import {pathToFileURL} from "node:url";
import {chromium} from "playwright";
const root=path.resolve(process.argv[2]);
const index=JSON.parse(await fs.readFile(path.join(root,'index.json')));
const browser=await chromium.launch({headless:true,executablePath:process.env.STUDY_CHROMIUM});
try{
for(const [label,width,height] of [['desktop',1440,960],['mobile',390,844]]){
 const tab=await browser.newPage({viewport:{width,height},acceptDownloads:true});
 const errors=[];
 tab.on('pageerror',e=>errors.push(e.message));
 await tab.route(/^https?:/,route=>route.abort());
 await tab.goto(pathToFileURL(path.join(root,'Browse.html')).href);
 await tab.locator('.entry').first().waitFor({timeout:10000});
 const css=s=>tab.locator(s);
 const txt=s=>css(s).textContent();
 assert.equal(await css('.entry').count(),15);
 assert.equal(await css('#problem').isVisible(),false);
 assert.equal(await tab.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
 await tab.screenshot({path:label+'.png',fullPage:false});
 await css('#papers').click();assert.equal(await css('.entry').count(),7);
 await css('#paper').selectOption('sulfur');
 assert.equal(await css('.entry').count(),1);
 assert.equal(await txt('#name'),'Wang et al. · JACS 2026');
 if(label==='desktop'){
   const wait=tab.waitForEvent('download');
   await css('#download').click();
   await (await wait).saveAs('sulfur-test.zip');
 }
 await css('#members button').last().click();
 assert.match(await txt('#name'),/rearrangement/);
 await css('#paper').selectOption('');
 await css('#jobs').click();
 assert.equal(await css('.entry').count(),Object.keys(index.workflows).length);
 await css('#search').fill('10.1021/jacs.6c16304 spirocycle');
 assert.ok(await css('.entry').count()>0);
 await css('#search').fill('no-such-molecule-xxxxx');
 assert.equal(await css('.entry').count(),0);
 await css('#search').fill('h3-pyscf');
 assert.equal(await css('.entry').count(),1);
 await css('#asset').selectOption('templates/step1.py');
 assert.match(await txt('#text'),/mcscf.CASSCF/);
 assert.equal(await tab.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
 if(label==='desktop'){
   const wait=tab.waitForEvent('download');
   await css('#download').click();
   await (await wait).saveAs('h3-test.zip');
   await tab.screenshot({path:'h3-preview.png'});
 }
 await css('#search').fill('');
 await css('#engine').selectOption('qchem');
 assert.ok((await css('.entry').count())>=10);
 assert.deepEqual(errors,[]);
 console.log(label,'filter, preview, navigation and layout passed');
 await tab.close();
}
}finally{await browser.close()}

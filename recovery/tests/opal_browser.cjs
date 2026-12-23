const {chromium}=require("playwright");
const assert=require("node:assert/strict");
(async()=>{
 const browser=await chromium.launch({args:['--use-fake-device-for-media-stream','--use-fake-ui-for-media-stream','--autoplay-policy=no-user-gesture-required']});
 try{
  const p=await browser.newPage({permissions:["microphone"]});
  const errors=[];
  p.on("pageerror",e=>errors.push(e.message));
  p.setDefaultTimeout(15000);
  await p.goto("http://127.0.0.1:8797");
  await p.fill("#code",process.env.REHEARSAL_PASSWORD);
  await p.click("#login button");
  await p.selectOption("#language","en");
  await p.check("#consent");await p.click("#start");
  await p.waitForSelector("#active");
  assert(await p.isHidden("#chatForm"));
  await p.waitForFunction(()=>document.querySelector("#events").textContent.includes("Recommendation"));
  await p.waitForFunction(()=>document.querySelector("#events").textContent.includes("Browser audio detected"));
  await p.waitForFunction(()=>document.querySelector("#transcript").textContent.includes("23 kg"));
  assert.equal(await p.locator("audio").count(),1);
  assert.equal(await p.locator("#transcript [data-kind=assistant]").count(),1);
  assert((await p.textContent("#models")).includes("Opal"));
  await p.click("#hangup");await p.waitForSelector("#setup");
  assert.equal(await p.locator("audio").count(),0);
  assert.deepEqual(errors,[]);
  console.log("Microphone to Opal mock, live tool, structured result, return audio, transcript and cleanup passed");
 }finally{await browser.close()}
})().catch(err=>{console.error(err.message);process.exitCode=1});

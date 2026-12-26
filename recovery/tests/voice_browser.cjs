const {chromium}=require("playwright");
const assert=require("node:assert/strict");
(async()=>{
  const browser=await chromium.launch({args:["--host-resolver-rules=MAP demo.p12w.xyz 127.0.0.1","--no-proxy-server",
    "--use-fake-device-for-media-stream","--use-fake-ui-for-media-stream","--autoplay-policy=no-user-gesture-required"]});
  try{
    const ctx=await browser.newContext({ignoreHTTPSErrors:true,permissions:["microphone"]});
    ctx.setDefaultTimeout(6500);
    ctx.on("page",p=>p.on("pageerror",err=>console.error(err.message)));
    await ctx.addInitScript(()=>{
      if(!navigator.mediaDevices)return;
      window.played=window.captured=window.upgrades=0;
      const start=AudioBufferSourceNode.prototype.start;
      AudioBufferSourceNode.prototype.start=function(...args){
        if(this.buffer.getChannelData(0).some(sample=>Math.abs(sample)>0.01))window.played++;
        return start.apply(this,args);
      };
      const get=navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices);
      navigator.mediaDevices.getUserMedia=async(...args)=>{
        window.captured++;
        return window.mic=await get(...args);
      };
      window.WebSocket=class extends WebSocket{constructor(...args){super(...args);window.upgrades++}};
    });
    const main=await ctx.newPage();
    await main.goto("https://demo.p12w.xyz/spreeair/");
    assert.equal(await main.evaluate(()=>document.featurePolicy.allowsFeature("microphone")),false);
    await main.fill("#code",process.env.REHEARSAL_PASSWORD);
    await main.click("#login button");
    await main.selectOption("#language","en");
    const opened=ctx.waitForEvent("page");
    await main.click("#openVoice");
    const voice=await opened;
    await voice.waitForLoadState();
    assert.equal(await voice.evaluate(()=>document.featurePolicy.allowsFeature("microphone")),true);
    assert(await voice.isDisabled("#talk"));
    assert.deepEqual(await voice.evaluate(()=>[captured,upgrades]),[0,0]);
    await voice.check("#agree");
    await voice.click("#talk");
    await voice.waitForFunction(()=>played>3);
    await voice.waitForFunction(()=>mic.getTracks().every(t=>t.readyState==="ended"));
    assert.deepEqual(await voice.evaluate(()=>[captured,upgrades]),[1,1]);
    await main.click("#logout");
    await main.waitForSelector("#login");
    console.log("TLS Chromium passed. Protected page, consent, single WSS, nonzero return audio, expiry and logout.");
  }finally{await browser.close()}
})().catch(err=>{console.error(err);process.exit(1)});

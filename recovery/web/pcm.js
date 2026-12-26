// AudioContext runs at 24 kHz. Keep only the current 20 ms packet.
class Capture extends AudioWorkletProcessor {
  constructor(){
    super();
    this.packet=new Int16Array(480);
    this.offset=0;
  }
  process(inputs){
    const channel=inputs[0]?.[0];
    if(!channel)return true;
    for(const sample of channel){
      this.packet[this.offset++]=Math.max(-32768,Math.min(32767,Math.round(sample*32768)));
      if(this.offset===480){
        this.port.postMessage(this.packet.buffer,[this.packet.buffer]);
        this.packet=new Int16Array(480);
        this.offset=0;
      }
    }
    return true;
  }
}
registerProcessor("spreeair-capture",Capture);

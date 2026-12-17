// Isolated browser APIs only. No network, devices or live accounts.
const vm = require('node:vm'), fs = require('node:fs'), assert = require('node:assert/strict')
const code = fs.readFileSync('homecore/telegram_dm_client/voice.txt', 'utf8').split('<script>')[1].split('</script>')[0]
async function trial(denied) {
  const button = {}, text = {}, speaker = {play: async () => {}}
  const track = {stop() { this.stopped = true }}
  const channel = {}, sent = []
  let ws, peer
  const context = {
    document: {querySelector: s => s === 'button' ? button : s === 'audio' ? speaker : text},
    location: {hash:'#link',host:'private'}, history:{replaceState(){}},
    navigator:{mediaDevices:{async getUserMedia(){
      if(denied) throw {name:'NotAllowedError'}
      return {getTracks:()=>[track],getAudioTracks:()=>[track]}
    }}},
    RTCPeerConnection:class {
      constructor(){peer=this}
      createDataChannel(){return channel}
      addTrack(t){assert.equal(t,track)}
      createOffer(){return {sdp:'browser'}}
      setLocalDescription(d){this.localDescription=d}
      setRemoteDescription(d){this.answer=d.sdp}
      close(){this.closed=true}
    },
    WebSocket:class {
      constructor(){ws=this}
      send(m){sent.push(m)}
      close(){this.closed=true}
    },
    window:{}, setTimeout(){}, clearTimeout(){}, MediaStream:class {}
  }
  vm.runInNewContext(code,context)
  await new Promise(setImmediate)
  if(denied){
    assert.match(text.textContent,/microphone/i)
    assert.equal(ws,undefined)
    return
  }
  ws.onopen()
  assert.deepEqual(sent,['link','browser'])
  await ws.onmessage({data:JSON.stringify({type:'applyAnswer',sdp:'provider'})})
  assert.equal(peer.answer,'provider')
  peer.ontrack({track:{kind:'audio'}})
  assert.ok(speaker.srcObject)
  channel.onopen()
  await ws.onmessage({data:JSON.stringify({type:'setAudioControls',controls:{microphoneMuted:false,speakerSuppressed:false}})})
  assert.equal(track.enabled,true)
  assert.equal(speaker.muted,false)
  await ws.onmessage({data:JSON.stringify({type:'setAudioControls',controls:{microphoneMuted:true,speakerSuppressed:true}})})
  assert.equal(track.enabled,false)
  assert.equal(speaker.muted,true)
  assert.equal(JSON.parse(sent.at(-1)).type,'audioControlsApplied')
  button.onclick()
  assert.ok(track.stopped && ws.closed && peer.closed)
}
trial(true).then(()=>trial(false))

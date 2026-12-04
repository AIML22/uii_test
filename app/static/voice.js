// Audio blobs and microphone streams are transient; transcripts use the normal chat pipeline.
const recordVoice = document.querySelector('#record-voice');
const voiceStatus = document.querySelector('#voice-status');
const stopSpeech = document.querySelector('#stop-speech');
let recorder = null, micStream = null, recordingTimer = null;
let playingAudio = null, speechController = null, playbackGeneration = 0;
let voiceRequest = null;
let pageLeaving = false;
function stopMicrophone() {
  clearTimeout(recordingTimer);
  micStream?.getTracks().forEach(track => track.stop()); micStream = null;
}
function stopPlayback() {
  playbackGeneration++;
  speechController?.abort(); speechController = null;
  if (playingAudio) { playingAudio.pause(); playingAudio.dispatchEvent(new Event('ended')); playingAudio = null; }
  stopSpeech.hidden = true;
}
stopSpeech.addEventListener('click', stopPlayback);
async function playMessage(id) {
  stopPlayback(); const generation = playbackGeneration;
  speechController = new AbortController(); const signal = speechController.signal;
  stopSpeech.hidden = false; voiceStatus.textContent = t('Загрузка…');
  try {
    let offset = 0;
    while (offset >= 0 && generation === playbackGeneration) {
      const response = await fetch('/api/voice/synthesize', {method:'POST', signal,
        headers:{'Content-Type':'application/json'}, body:JSON.stringify({message_id:Number(id), offset})});
      if (!response.ok) { const data = await response.json(); throw new Error(data.detail); }
      offset = Number(response.headers.get('X-Next-Offset'));
      const url = URL.createObjectURL(await response.blob());
      try {
        if (generation !== playbackGeneration) break;
        playingAudio = new Audio(url); voiceStatus.textContent = '';
        await new Promise((resolve, reject) => {
          playingAudio.addEventListener('ended', resolve, {once:true});
          playingAudio.addEventListener('error', () => reject(new Error(t('Не удалось обработать аудио. Повторите попытку.'))), {once:true});
          playingAudio.play().catch(reject);
        });
      } finally { URL.revokeObjectURL(url); }
    }
  } catch (error) { if (error.name !== 'AbortError') voiceStatus.textContent = error.message || t('Не удалось обработать аудио. Повторите попытку.'); }
  finally { if (generation === playbackGeneration) { playingAudio = null; stopSpeech.hidden = true; } }
}
function attachSpeechButtons() {
  document.querySelectorAll('#messages .assistant[data-message-id]').forEach(message => {
    if (message.querySelector('.speak-message')) return;
    const speak = document.createElement('button'); speak.type = 'button'; speak.className = 'speak-message';
    speak.textContent = '🔊 ' + t('Озвучить');
    speak.addEventListener('click', () => playMessage(message.dataset.messageId));
    message.append(speak);
  });
}
attachSpeechButtons();
new MutationObserver(attachSpeechButtons).observe(document.querySelector('#messages'), {childList:true, subtree:true});
recordVoice.addEventListener('click', async () => {
  if (recorder?.state === 'recording') { recorder.stop(); return; }
  if (button.disabled) return;
  if (!navigator.mediaDevices?.getUserMedia || !window.MediaRecorder) { voiceStatus.textContent = t('Браузер не поддерживает запись голоса.'); return; }
  stopPlayback(); button.disabled = true;
  try {
    micStream = await navigator.mediaDevices.getUserMedia({audio:true});
    const mime = ['audio/webm;codecs=opus','audio/mp4','audio/ogg;codecs=opus'].find(type => MediaRecorder.isTypeSupported(type));
    recorder = mime ? new MediaRecorder(micStream,{mimeType:mime}) : new MediaRecorder(micStream);
    const chunks = []; let size = 0;
    recorder.addEventListener('dataavailable', event => {
      if (event.data.size) { chunks.push(event.data); size += event.data.size; }
      if (size > 8*1024*1024 && recorder.state === 'recording') recorder.stop();
    });
    recorder.addEventListener('stop', async () => {
      stopMicrophone();
      if (pageLeaving) return;
      recordVoice.textContent = '🎙 ' + t('Записать голос'); recordVoice.disabled = true;
      try {
        if (size > 8*1024*1024) throw new Error(t('Запись слишком большая (максимум 8 МБ).'));
        voiceStatus.textContent = t('Распознавание речи…');
        voiceRequest = new AbortController();
        const blob = new Blob(chunks,{type:recorder.mimeType});
        const response = await fetch('/api/voice/transcribe',{method:'POST', headers:{'Content-Type':blob.type}, body:blob, signal:voiceRequest.signal});
        const data = await response.json();
        if (response.status === 401) await expireIdentity();
        if (!response.ok) throw new Error(data.detail || t('Не удалось распознать текст.'));
        append('user',data.transcript);
        if (data.answer) { append('assistant',data.answer,data.message_id); voiceStatus.textContent = ''; }
        else voiceStatus.textContent = data.detail;
      } catch (error) { if(error.name !== 'AbortError') voiceStatus.textContent = error.message; }
      finally { recordVoice.disabled = false; button.disabled = false; voiceRequest = null; }
    },{once:true});
    recorder.start(1000); recordVoice.textContent = '⏹ ' + t('Остановить запись');
    voiceStatus.textContent = t('Запись… Нажмите кнопку ещё раз для отправки.');
    recordingTimer = setTimeout(()=>{if(recorder.state==='recording')recorder.stop();},60000);
  } catch { stopMicrophone(); button.disabled=false; voiceStatus.textContent = t('Разрешите доступ к микрофону.'); }
});
window.addEventListener('pagehide',()=>{pageLeaving=true;voiceRequest?.abort();stopMicrophone();stopPlayback();});

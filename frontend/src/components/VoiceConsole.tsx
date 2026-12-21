import { useRef, useState } from 'react';
import { Mic, Square, Loader2 } from 'lucide-react';
import { ApiError, sendVoiceTurn } from '../api';
import type { VoiceTurnResponse } from '../types';

interface VoiceConsoleProps {
  disabled?: boolean;
  conversationId: string | null;
  history: Array<{ role: string; content: string }>;
  onVoiceResult: (result: VoiceTurnResponse) => void;
  onVoiceError: (message: string) => void;
}

export function VoiceConsole({
  disabled,
  conversationId,
  history,
  onVoiceResult,
  onVoiceError,
}: VoiceConsoleProps) {
  const [recording, setRecording] = useState(false);
  const [processing, setProcessing] = useState(false);
  const [hint, setHint] = useState('');
  const startedAtRef = useRef(0);
  const recorderRef = useRef<MediaRecorder | null>(null);
  const chunksRef = useRef<Blob[]>([]);
  const streamRef = useRef<MediaStream | null>(null);

  async function isSilent(blob: Blob): Promise<boolean> {
    if (!blob.size) return true;
    try {
      const context = new AudioContext();
      try {
        const decoded = await context.decodeAudioData(await blob.arrayBuffer());
        let energy = 0;
        let samples = 0;
        for (let channel = 0; channel < decoded.numberOfChannels; channel++) {
          const data = decoded.getChannelData(channel);
          const stride = Math.max(1, Math.floor(data.length / 12000));
          for (let i = 0; i < data.length; i += stride) {
            energy += data[i] * data[i];
            samples++;
          }
        }
        return samples === 0 || Math.sqrt(energy / samples) < 0.008;
      } finally {
        await context.close();
      }
    } catch {
      return blob.size < 1200;
    }
  }

  async function startRecording() {
    if (disabled || processing || recording) return;
    if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === 'undefined') {
      onVoiceError('Voice recording is not supported in this browser.');
      return;
    }
    try {
      setHint('');
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      streamRef.current = stream;
      const mimeType = MediaRecorder.isTypeSupported('audio/webm;codecs=opus')
        ? 'audio/webm;codecs=opus'
        : MediaRecorder.isTypeSupported('audio/webm')
          ? 'audio/webm'
          : '';
      const recorder = mimeType ? new MediaRecorder(stream, { mimeType }) : new MediaRecorder(stream);
      chunksRef.current = [];
      recorder.ondataavailable = (evt) => {
        if (evt.data.size > 0) chunksRef.current.push(evt.data);
      };
      recorder.onstop = async () => {
        stream.getTracks().forEach((t) => t.stop());
        streamRef.current = null;
        const blob = new Blob(chunksRef.current, { type: mimeType || 'audio/webm' });
        const durationMs = performance.now() - startedAtRef.current;
        if (blob.size < 200 || durationMs < 300) {
          setHint('Speak for at least 300 ms, then try again.');
          return;
        }
        if (await isSilent(blob)) {
          setHint('No speech detected. Try speaking a little louder.');
          return;
        }
        await uploadAudio(blob);
      };
      recorder.start();
      startedAtRef.current = performance.now();
      recorderRef.current = recorder;
      setRecording(true);
    } catch (err) {
      onVoiceError(err instanceof Error ? err.message : 'Microphone access denied.');
    }
  }

  function stopRecording() {
    if (recorderRef.current && recorderRef.current.state !== 'inactive') {
      recorderRef.current.stop();
    }
    setRecording(false);
  }

  async function uploadAudio(blob: Blob) {
    setProcessing(true);
    try {
      const res = await sendVoiceTurn({
        audioBlob: blob,
        filename: 'voice.webm',
        languageCode: 'hi-IN',
        conversationId,
        history,
      });
      if (res.audio_base64) {
        try {
          const binary = atob(res.audio_base64);
          const bytes = new Uint8Array(binary.length);
          for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
          const mimeType = res.audio_mime_type === 'audio/mpeg' ? 'audio/mpeg' : 'audio/wav';
          const audioBlob = new Blob([bytes], { type: mimeType });
          const url = URL.createObjectURL(audioBlob);
          const audio = new Audio(url);
          audio.onended = () => URL.revokeObjectURL(url);
          await audio.play().catch(() => {
            // browser autoplay policy fallback ignored
          });
        } catch {
          // ignore playback decoding error
        }
      }
      onVoiceResult(res);
    } catch (err) {
      if (err instanceof ApiError && err.status === 503) {
        onVoiceError(
          `Voice unavailable (503): ${err.message || 'SARVAM_API_KEY is not configured on the backend.'}`,
        );
      } else {
        onVoiceError(err instanceof Error ? err.message : 'Voice turn failed.');
      }
    } finally {
      setProcessing(false);
    }
  }

  return (
    <div className="relative">
    <button
      type="button"
      onClick={recording ? stopRecording : startRecording}
      disabled={disabled || processing}
      title={recording ? 'Stop & send voice command' : 'Speak Hinglish / English order (Sarvam STT/TTS)'}
      className={`flex h-10 w-10 shrink-0 items-center justify-center rounded-xl border transition ${
        recording
          ? 'animate-pulse border-red-400 bg-red-500 text-white shadow-sm'
          : processing
            ? 'border-orange-200 bg-orange-50 text-orange-500'
            : 'border-stone-200 bg-white text-stone-600 hover:border-orange-300 hover:bg-orange-50 hover:text-orange-600'
      } disabled:cursor-not-allowed disabled:opacity-50`}
    >
      {processing ? (
        <Loader2 className="h-4 w-4 animate-spin" />
      ) : recording ? (
        <Square className="h-4 w-4 fill-current" />
      ) : (
        <Mic className="h-4 w-4" />
      )}
    </button>
    {hint && <span role="status" className="absolute right-0 top-full z-10 mt-1 w-52 rounded-lg bg-stone-900 px-2 py-1 text-[11px] text-white">{hint}</span>}
    </div>
  );
}

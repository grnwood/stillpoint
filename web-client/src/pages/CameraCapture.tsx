import { useEffect, useRef, useState } from 'react';
import { captureVideoPhoto } from '../lib/camera-photo';

interface CameraCaptureProps {
  stream: MediaStream | null;
  error: string;
  onCapture: (file: File) => void;
  onClose: () => void;
  onChoosePhoto: () => void;
}

export function CameraCapture({ stream, error, onCapture, onClose, onChoosePhoto }: CameraCaptureProps) {
  const videoRef = useRef<HTMLVideoElement>(null);
  const mounted = useRef(true);
  const [ready, setReady] = useState(false);
  const [capturing, setCapturing] = useState(false);
  const [captureError, setCaptureError] = useState('');

  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);

  useEffect(() => {
    const video = videoRef.current;
    if (!video || !stream) return;
    video.srcObject = stream;
    return () => { video.srcObject = null; };
  }, [stream]);

  const capture = async () => {
    const video = videoRef.current;
    if (!video || !ready || capturing) return;
    setCapturing(true);
    setCaptureError('');
    try {
      const file = await captureVideoPhoto(video);
      if (mounted.current) onCapture(file);
    } catch (err) {
      if (mounted.current) {
        setCaptureError(err instanceof Error ? err.message : 'Could not capture the photo.');
        setCapturing(false);
      }
    }
  };

  return (
    <div role="dialog" aria-modal="true" aria-label="Take a photo" style={{
      position: 'fixed', inset: 0, zIndex: 100, background: 'rgba(0,0,0,0.85)',
      display: 'flex', alignItems: 'center', justifyContent: 'center', padding: '12px',
    }}>
      <div style={{ width: '100%', maxWidth: '520px', background: '#151515', color: '#fff', borderRadius: '10px', padding: '12px', boxSizing: 'border-box' }}>
        <video
          ref={videoRef}
          autoPlay
          playsInline
          muted
          onLoadedData={() => setReady(true)}
          onError={() => { setReady(false); setCaptureError('The camera preview could not start.'); }}
          style={{ display: stream ? 'block' : 'none', width: '100%', maxHeight: '55vh', objectFit: 'contain', background: '#000', borderRadius: '6px' }}
        />
        {!ready && !error && !captureError && <p role="status">{stream ? 'Starting preview…' : 'Opening camera…'}</p>}
        {(error || captureError) && <p role="alert" style={{ color: '#ffb4b4' }}>{error || captureError}</p>}
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: '8px', justifyContent: 'center', marginTop: '12px' }}>
          <button type="button" onClick={onClose} disabled={capturing}>Cancel</button>
          <button type="button" onClick={capture} disabled={!ready || capturing || !!error} style={{ color: '#111', background: '#fff' }}>
            {capturing ? 'Capturing…' : 'Take photo'}
          </button>
          {(error || captureError) && <button type="button" onClick={onChoosePhoto} disabled={capturing}>Choose photo</button>}
        </div>
      </div>
    </div>
  );
}

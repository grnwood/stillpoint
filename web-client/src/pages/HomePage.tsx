import React, { useEffect, useRef, useState } from 'react';
import ReactMarkdown from 'react-markdown';
import boldIcon from '../assets/bold.svg';
import checkboxIcon from '../assets/checkbox.svg';
import italicIcon from '../assets/italic.svg';
import linkIcon from '../assets/link.svg';
import mindmapIcon from '../assets/mindmap.svg';
import addPageIcon from '../assets/addpage.svg';
import addImageIcon from '../assets/add-image.svg';
import cameraIcon from '../assets/camera.svg';
import microphoneIcon from '../assets/microphone.svg';
import { APIError, APIClient } from '../lib/api';
import { hasPageEdits, reconcilePageContent } from '../lib/page-sync';
import { photoDimensions } from '../lib/camera-photo';
import { CameraCapture } from './CameraCapture';

type SaveStatus = 'idle' | 'saving' | 'saved' | 'error';

type Vault = { name: string; path: string };

type HomePageProps = {
  apiClient: APIClient;
  vaultKey: string;
  activeVault: Vault;
  knownVaults: Vault[];
  onSwitchVault: (vault: Vault) => void;
  onChooseVault: () => void;
  headerLeft?: React.ReactNode;
  onLogout?: () => void;
};

export const HomePage: React.FC<HomePageProps> = ({ apiClient, vaultKey, activeVault, knownVaults, onSwitchVault, onChooseVault, headerLeft, onLogout }) => {
  const CACHE_PREFIX = `stillpoint.page.cache.${vaultKey}.`;
  const SERVER_PREFIX = `stillpoint.page.server.${vaultKey}.`;
  const [recentPages, setRecentPages] = useState<any[]>([]);
  const [loading, setLoading] = useState(true);
  const [activePath, setActivePath] = useState('');
  const [content, setContent] = useState('');
  const [serverContent, setServerContent] = useState<string | null>(null);
  const [serverHash, setServerHash] = useState<string | null>(null);
  const [loadingPage, setLoadingPage] = useState(false);
  const [hydrating, setHydrating] = useState(false);
  const [conflict, setConflict] = useState(false);
  const [attachments, setAttachments] = useState<string[]>([]);
  const [saveStatus, setSaveStatus] = useState<SaveStatus>('idle');
  const [error, setError] = useState('');
  const [searchQuery, setSearchQuery] = useState('');
  const [searchResults, setSearchResults] = useState<any[]>([]);
  const [searchLoading, setSearchLoading] = useState(false);
  const [tags, setTags] = useState<string[]>([]);
  const [tagMatches, setTagMatches] = useState<string[]>([]);
  const [tagQuery, setTagQuery] = useState<string | null>(null);
  const [isEditing, setIsEditing] = useState(false);
  const [cameraOpen, setCameraOpen] = useState(false);
  const [cameraStream, setCameraStream] = useState<MediaStream | null>(null);
  const [cameraError, setCameraError] = useState('');
  const [isAttachingImage, setIsAttachingImage] = useState(false);
  const [isRecordingAudio, setIsRecordingAudio] = useState(false);
  const [isRecordingPaused, setIsRecordingPaused] = useState(false);
  const [audioSupportError, setAudioSupportError] = useState('');
  const [audioPlayback, setAudioPlayback] = useState<{ src: string; label: string; playing: boolean; current: number; duration: number } | null>(null);
  const [recordElapsed, setRecordElapsed] = useState(0);
  const editorRef = useRef<HTMLTextAreaElement | null>(null);
  const contentTopRef = useRef<HTMLDivElement | null>(null);
  const imageInputRef = useRef<HTMLInputElement | null>(null);
  const cameraStreamRef = useRef<MediaStream | null>(null);
  const cameraRequest = useRef(0);
  const imageBusy = useRef(false);
  const micInputRef = useRef<HTMLInputElement | null>(null);
  const audioRecorderRef = useRef<MediaRecorder | null>(null);
  const audioStreamRef = useRef<MediaStream | null>(null);
  const audioChunksRef = useRef<BlobPart[]>([]);
  const audioElementRef = useRef<HTMLAudioElement | null>(null);
  const recordStartRef = useRef<number | null>(null);
  const recordTimerRef = useRef<number | null>(null);
  const recordAccumulatedRef = useRef(0);

  useEffect(() => () => {
    cameraRequest.current++;
    cameraStreamRef.current?.getTracks().forEach((track) => track.stop());
    cameraStreamRef.current = null;
  }, []);

  const cleanupRecordingState = () => {
    if (recordTimerRef.current) {
      window.clearInterval(recordTimerRef.current);
      recordTimerRef.current = null;
    }
    recordStartRef.current = null;
    recordAccumulatedRef.current = 0;
    setIsRecordingPaused(false);
    setRecordElapsed(0);
  };
  const saveTimeoutRef = useRef<number | null>(null);
  const contentRef = useRef(content);
  const serverContentRef = useRef(serverContent);
  const pageGeneration = useRef(0);
  const saveEpoch = useRef(0);
  const savingPage = useRef<number | null>(null);
  const failedSave = useRef<{ generation: number; content: string } | null>(null);
  useEffect(() => () => { pageGeneration.current++; }, []);
  const toolbarButtonStyle: React.CSSProperties = {
    padding: '6px 10px',
    border: '1px solid #222',
    borderRadius: '6px',
    backgroundColor: '#222',
    color: '#fff',
    cursor: 'pointer'
  };
  const toolbarIconStyle: React.CSSProperties = {
    width: '18px',
    height: '18px',
    filter: 'brightness(0) invert(1)'
  };
  const stripImageParams = (src: string) => src.replace(/\{[^}]*\}\s*$/, '');
  const checkboxRegex = /^\s*\(( |x|X)\)\s+(.*)$/;

  const formatPagePath = (path: string) => {
    if (!path) return '';
    const parts = path.split('/').filter(Boolean);
    if (parts.length === 0) return '';
    const last = parts[parts.length - 1];
    parts[parts.length - 1] = last.endsWith('.txt') ? last.slice(0, -4) : last;
    return parts.join(':');
  };

  const pageName = activePath ? formatPagePath(activePath) : '';

  const leaveVault = (action: () => void) => {
    if (cameraOpen || imageBusy.current) {
      setError('Finish attaching the photo before leaving this vault.');
      return;
    }
    if (isRecordingAudio) {
      setError('Finish the audio recording before leaving this vault.');
      return;
    }
    if (activePath && !hydrating && !loadingPage && content !== serverContent) {
      // Keep unsaved edits with their original vault even if the network is down.
      localStorage.setItem(`${CACHE_PREFIX}${activePath}`, content);
      if (serverContent !== null) localStorage.setItem(`${SERVER_PREFIX}${activePath}`, serverContent);
    }
    stopAudioPlayback();
    action();
  };

  const toPageRelativePath = (attachmentPath: string) => {
    if (!attachmentPath || !activePath) return attachmentPath;
    const pageParts = activePath.replace(/^\/+/, '').split('/');
    pageParts.pop(); // remove filename
    const targetParts = attachmentPath.replace(/^\/+/, '').split('/');
    let i = 0;
    while (i < pageParts.length && i < targetParts.length && pageParts[i] === targetParts[i]) {
      i++;
    }
    const upCount = pageParts.length - i;
    const relParts: string[] = [];
    for (let u = 0; u < upCount; u++) relParts.push('..');
    relParts.push(...targetParts.slice(i));
    const rel = relParts.join('/');
    if (!rel) return './';
    if (!rel.startsWith('../')) return `./${rel}`;
    return rel;
  };

  // Helper to create a new page at the current level
  const handleCreateNewPage = async () => {
    if (cameraOpen || imageBusy.current) return;
    const nameInput = window.prompt('Enter a page name');
    if (nameInput === null) return;
    const rawName = nameInput.trim();
    if (!rawName) {
      setError('Please provide a page name.');
      return;
    }
    const normalizedName = rawName
      .replace(/\\/g, '/')
      .replace(/\/+/g, '/')
      .replace(/^\/|\/$/g, '');
    const nameParts = normalizedName.split('/').filter(Boolean);
    const lastPart = nameParts.pop() || '';
    const baseName = lastPart.endsWith('.txt') ? lastPart.slice(0, -4).trim() : lastPart.trim();
    if (!baseName) {
      setError('Please provide a page name.');
      return;
    }

    setError('');
    let basePath = activePath || '/';
    if (basePath.endsWith('.txt')) basePath = basePath.slice(0, -4);
    if (basePath.endsWith('/')) basePath = basePath.slice(0, -1);
    const parent = basePath.split('/').slice(0, -1).join('/') || '';
    const inputParent = nameParts.join('/');
    const combinedParent = [parent, inputParent].filter(Boolean).join('/');
    const newPath = `${combinedParent ? combinedParent + '/' : ''}${baseName}/${baseName}.txt`;
    try {
      await apiClient.writePage(newPath, '', undefined);
      const pageInfo = await apiClient.readPage(newPath);
      pageGeneration.current++;
      setActivePath(newPath);
      setContent(pageInfo.content);
      setIsEditing(true);
      setSaveStatus('idle');
      setServerContent(pageInfo.content ?? '');
      setServerHash(pageInfo.content_sha256);
      setConflict(false);
      setAttachments([]);
    } catch (err: any) {
      setError(err.message || 'Failed to create new page');
    }
  };

  const handleImageButtonClick = () => {
    if (!activePath) {
      setError('Open or create a page before attaching images.');
      return;
    }
    if (!imageBusy.current && !loadingPage && !hydrating) imageInputRef.current?.click();
  };

  const closeCamera = () => {
    cameraRequest.current++;
    cameraStreamRef.current?.getTracks().forEach((track) => track.stop());
    cameraStreamRef.current = null;
    setCameraStream(null);
    setCameraOpen(false);
  };

  const handleCameraButtonClick = async () => {
    if (!activePath) {
      setError('Open or create a page before attaching images.');
      return;
    }
    if (cameraOpen || imageBusy.current || loadingPage || hydrating) return;
    const request = ++cameraRequest.current;
    setCameraOpen(true);
    setCameraError('');
    setError('');
    if (!navigator.mediaDevices?.getUserMedia) {
      setCameraError('Camera access requires HTTPS and a compatible browser. You can choose an existing photo instead.');
      return;
    }
    try {
      let stream: MediaStream;
      try {
        stream = await navigator.mediaDevices.getUserMedia({
          audio: false,
          video: {
            facingMode: { ideal: 'environment' },
            width: { ideal: 1280, max: 1280 },
            height: { ideal: 720, max: 960 },
            frameRate: { ideal: 15, max: 30 },
          },
        });
      } catch (err) {
        if (request !== cameraRequest.current) return;
        if (!(err instanceof Error) || err.name !== 'OverconstrainedError') throw err;
        stream = await navigator.mediaDevices.getUserMedia({
          audio: false,
          video: { facingMode: { ideal: 'environment' }, width: { ideal: 640 }, height: { ideal: 480 }, frameRate: { ideal: 15 } },
        });
      }
      if (request !== cameraRequest.current) {
        stream.getTracks().forEach((track) => track.stop());
        return;
      }
      cameraStreamRef.current = stream;
      setCameraStream(stream);
    } catch (err) {
      if (request !== cameraRequest.current) return;
      const message = err instanceof Error && err.name === 'NotAllowedError'
        ? 'Camera permission was denied. Enable camera access in your browser or choose an existing photo.'
        : 'Could not open the camera. Close other apps using the camera or choose an existing photo.';
      setCameraError(message);
    }
  };

  const handleMicButtonClick = () => {
    if (!activePath) {
      setError('Open or create a page before attaching audio.');
      return;
    }
    if (isRecordingAudio) {
      stopAudioRecording();
    } else {
      startAudioRecording();
    }
  };

  const downscaleImageIfNeeded = async (file: File): Promise<File> => {
    const MAX_DIMENSION = 640;
    const TARGET_SIZE = 0.5 * 1024 * 1024;
    const MAX_SAFE_SIZE = 8 * 1024 * 1024;
    if (!file.type.startsWith('image/') || file.size <= TARGET_SIZE || file.size > MAX_SAFE_SIZE) return file;
    let bitmap: ImageBitmap | null = null;
    let canvas: HTMLCanvasElement | null = null;
    try {
      bitmap = await createImageBitmap(file, { resizeWidth: MAX_DIMENSION, resizeQuality: 'medium' });
      const dimensions = photoDimensions(bitmap.width, bitmap.height, MAX_DIMENSION);
      canvas = document.createElement('canvas');
      canvas.width = dimensions.width;
      canvas.height = dimensions.height;
      const ctx = canvas.getContext('2d');
      if (!ctx) return file;
      ctx.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
      bitmap.close();
      bitmap = null;
      const blob = await new Promise<Blob | null>((resolve) =>
        canvas!.toBlob((b) => resolve(b), 'image/jpeg', 0.5)
      );
      if (!blob) return file;
      return new File([blob], `${file.name.replace(/\.[^.]+$/, '')}.jpg`, { type: 'image/jpeg', lastModified: Date.now() });
    } catch {
      return file;
    } finally {
      bitmap?.close();
      if (canvas) {
        canvas.width = 1;
        canvas.height = 1;
      }
    }
  };

  const attachImages = async (files: File[], resize: boolean) => {
    if (!files.length || !activePath || imageBusy.current) return;
    imageBusy.current = true;
    setIsAttachingImage(true);
    const path = activePath;
    const generation = pageGeneration.current;
    setError('');
    try {
      for (const file of files) {
        const processed = resize ? await downscaleImageIfNeeded(file) : file;
        if (generation !== pageGeneration.current) return;
        const result = await apiClient.attachFiles(path, [processed]);
        if (generation !== pageGeneration.current) return;
        const attachmentPaths = result.attachments || [];
        if (!attachmentPaths.length) throw new Error('The server did not return an attachment.');
        setAttachments((prev) => Array.from(new Set([...prev, ...attachmentPaths])));
        setContent((prev) => {
          const md = attachmentPaths.map((p) => `![](${toPageRelativePath(p)})`).join('\n');
          return prev ? `${prev}\n\n${md}\n` : `${md}\n`;
        });
      }
    } catch (err: any) {
      if (generation === pageGeneration.current) setError(err.message || 'Failed to attach images');
    } finally {
      imageBusy.current = false;
      if (generation === pageGeneration.current) setIsAttachingImage(false);
    }
  };

  const handleImagesSelected = (event: React.ChangeEvent<HTMLInputElement>) => {
    const files = Array.from(event.target.files || []);
    event.target.value = '';
    void attachImages(files, true);
  };

  const handleCameraPhoto = (file: File) => {
    closeCamera();
    void attachImages([file], false);
  };

  const handleAudioSelected = async (event: React.ChangeEvent<HTMLInputElement>) => {
    const files = Array.from(event.target.files || []);
    event.target.value = '';
    if (!files.length || !activePath) return;
    await processAudioFiles(files);
  };

  const processAudioFiles = async (files: File[]) => {
    setError('');
    try {
      const result = await apiClient.attachFiles(activePath, files);
      const attachmentPaths = result.attachments || [];
      if (!attachmentPaths.length) return;
      setAttachments((prev) => Array.from(new Set([...prev, ...attachmentPaths])));
      setContent((prev) => {
        const md = attachmentPaths.map((p) => `[Audio clip](${toPageRelativePath(p)})`).join('\n');
        return prev ? `${prev}\n\n${md}\n` : `${md}\n`;
      });
    } catch (err: any) {
      setError(err.message || 'Failed to attach audio');
    }
  };

  const startAudioRecording = async () => {
    if (!activePath) return;
    try {
      const mediaDevices = navigator.mediaDevices;
      const mediaRecorderSupported = typeof (window as any).MediaRecorder !== 'undefined';
      if (!mediaDevices || typeof mediaDevices.getUserMedia !== 'function' || !mediaRecorderSupported) {
        setAudioSupportError('Microphone was blocked. Try HTTPS/localhost or disable Brave shields; falling back to file picker.');
        micInputRef.current?.click();
        return;
      }
      setError('');
      setAudioSupportError('');
      const stream = await mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } });
      const preferred = ['audio/webm;codecs=opus', 'audio/webm', 'audio/ogg', 'audio/mp4', 'audio/mpeg'];
      const mimeType = preferred.find((t) => (window as any).MediaRecorder?.isTypeSupported?.(t)) || '';
      const recorder = mimeType ? new MediaRecorder(stream, { mimeType }) : new MediaRecorder(stream);
      audioRecorderRef.current = recorder;
      audioStreamRef.current = stream;
      audioChunksRef.current = [];
      recordStartRef.current = Date.now();
      recordAccumulatedRef.current = 0;
      setRecordElapsed(0);
      setIsRecordingPaused(false);
      recorder.ondataavailable = (e) => {
        if (e.data && e.data.size > 0) {
          audioChunksRef.current.push(e.data);
        }
      };
      recorder.onstop = async () => {
        const chunks = audioChunksRef.current;
        audioChunksRef.current = [];
        await handleRecordingFinished(chunks, recorder.mimeType || mimeType || 'audio/webm');
      };
      recorder.start();
      setIsRecordingAudio(true);
      recordTimerRef.current = window.setInterval(() => {
        if (recordStartRef.current) {
          const elapsed = recordAccumulatedRef.current + ((Date.now() - recordStartRef.current) / 1000);
          setRecordElapsed(Math.floor(elapsed));
        }
      }, 500);
    } catch (err: any) {
      micInputRef.current?.click();
      setAudioSupportError('Mic recording failed. Use HTTPS/localhost or disable Brave shields; falling back to file picker.');
      setError(err?.message || 'Audio recording failed; falling back to file picker.');
    }
  };

  const handleRecordingFinished = async (chunks: BlobPart[], mimeType: string) => {
    const stream = audioStreamRef.current;
    if (stream) {
      stream.getTracks().forEach((t) => t.stop());
      audioStreamRef.current = null;
    }
    audioRecorderRef.current = null;
    cleanupRecordingState();
    setIsRecordingAudio(false);
    if (!chunks.length) return;
    const blob = new Blob(chunks, { type: mimeType || 'audio/webm' });
    const file = new File([blob], `audio-${Date.now()}.webm`, { type: blob.type || 'audio/webm' });
    await processAudioFiles([file]);
  };

  const stopAudioRecording = async () => {
    const recorder = audioRecorderRef.current;
    if (recorder) {
      // If paused, ensure timer accumulation reflects paused time
      if (recorder.state === 'paused' && recordStartRef.current) {
        recordAccumulatedRef.current += (Date.now() - recordStartRef.current) / 1000;
        recordStartRef.current = null;
      }
      try {
        recorder.stop();
      } catch {
        await handleRecordingFinished([], recorder.mimeType || 'audio/webm');
      }
    } else {
      await handleRecordingFinished([], 'audio/webm');
    }
    cleanupRecordingState();
    setIsRecordingAudio(false);
  };

  const stopAudioPlayback = () => {
    if (audioElementRef.current) {
      audioElementRef.current.pause();
      audioElementRef.current.currentTime = 0;
      audioElementRef.current = null;
    }
    setAudioPlayback(null);
  };

  const playAudio = (src: string, label: string) => {
    stopAudioPlayback();
    try {
      const audio = new Audio(src);
      audioElementRef.current = audio;
      const applyState = () => {
        setAudioPlayback({
          src,
          label,
          playing: !audio.paused,
          current: audio.currentTime || 0,
          duration: audio.duration && !Number.isNaN(audio.duration) ? audio.duration : 0
        });
      };
      audio.onloadedmetadata = applyState;
      audio.ontimeupdate = applyState;
      audio.onended = () => stopAudioPlayback();
      audio.play().then(() => {
        applyState();
      }).catch(() => {
        window.open(src, '_blank', 'noopener,noreferrer');
        stopAudioPlayback();
      });
    } catch (err) {
      setError((err as Error)?.message || 'Failed to play audio');
    }
  };

  const toggleAudioPlayback = () => {
    const audio = audioElementRef.current;
    if (!audio) return;
    if (audio.paused) {
      audio.play().then(() => {
        setAudioPlayback((prev) => prev ? { ...prev, playing: true } : prev);
      }).catch(() => {
        setError('Unable to resume audio');
      });
    } else {
      audio.pause();
      setAudioPlayback((prev) => prev ? { ...prev, playing: false } : prev);
    }
  };

  const pauseAudioRecording = () => {
    const recorder = audioRecorderRef.current;
    if (recorder && recorder.state === 'recording') {
      recorder.pause();
      if (recordStartRef.current) {
        recordAccumulatedRef.current += (Date.now() - recordStartRef.current) / 1000;
      }
      recordStartRef.current = null;
      if (recordTimerRef.current) {
        window.clearInterval(recordTimerRef.current);
        recordTimerRef.current = null;
      }
      setIsRecordingPaused(true);
      setRecordElapsed(Math.floor(recordAccumulatedRef.current));
    }
  };

  const resumeAudioRecording = () => {
    const recorder = audioRecorderRef.current;
    if (recorder && recorder.state === 'paused') {
      recorder.resume();
      recordStartRef.current = Date.now();
      setIsRecordingPaused(false);
      recordTimerRef.current = window.setInterval(() => {
        if (recordStartRef.current) {
          const elapsed = recordAccumulatedRef.current + ((Date.now() - recordStartRef.current) / 1000);
          setRecordElapsed(Math.floor(elapsed));
        }
      }, 500);
    }
  };

  const resolveVaultPath = (basePath: string, src: string) => {
    if (!src) return '';
    if (src.startsWith('http://') || src.startsWith('https://') || src.startsWith('data:') || src.startsWith('blob:')) {
      return src;
    }
    const cleanSrc = src.replace(/\\/g, '/');
    if (cleanSrc.startsWith('/')) {
      return cleanSrc;
    }
    const baseParts = basePath.split('/').filter(Boolean);
    baseParts.pop();
    const combined = [...baseParts, ...cleanSrc.split('/')];
    const stack: string[] = [];
    for (const part of combined) {
      if (!part || part === '.') continue;
      if (part === '..') {
        stack.pop();
        continue;
      }
      stack.push(part);
    }
    return `/${stack.join('/')}`;
  };

  const buildFileUrl = (vaultPath: string) => {
    if (!vaultPath) return '';
    return apiClient.rawFileUrl(vaultPath);
  };

  const resolveWikiTarget = (raw: string) => {
    const trimmed = raw.trim();
    const normalized = trimmed.startsWith(':') ? trimmed.slice(1) : trimmed;
    const clean = normalized.replace(/\\/g, '/');
    if (clean.startsWith('/')) {
      return clean;
    }
    return `/${clean}`;
  };

  const markdownComponents = {
    a: ({ href, children }: { href?: string; children?: React.ReactNode }) => {
      if (!href) {
        return <span>{children}</span>;
      }
      const cleanedHref = href.trim();
      const isAudio = cleanedHref.match(/\.(wav|mp3|m4a|ogg|webm)$/i);
      if (isAudio) {
        const vaultPath = resolveAttachmentPath(cleanedHref);
        const audioSrc = buildFileUrl(vaultPath);
        const label = React.Children.toArray(children).map((c) => (typeof c === 'string' ? c : '')).join('') || 'Audio clip';
        return (
          <button
            type="button"
            onClick={(e) => {
              e.preventDefault();
              playAudio(audioSrc, label);
            }}
            style={{
              background: 'none',
              border: '1px solid #ccc',
              padding: '6px 10px',
              borderRadius: '6px',
              cursor: 'pointer'
            }}
          >
            🎧 {children}
          </button>
        );
      }
      if (cleanedHref.startsWith(':') || cleanedHref.startsWith('/')) {
        const targetPath = resolveWikiTarget(cleanedHref);
        return (
          <button
            type="button"
            onClick={() => openPage(targetPath)}
            style={{
              background: 'none',
              border: 'none',
              padding: 0,
              color: '#7db7ff',
              textDecoration: 'underline',
              cursor: 'pointer'
            }}
          >
            {children}
          </button>
        );
      }
      return (
        <a href={cleanedHref} target="_blank" rel="noreferrer">
          {children}
        </a>
      );
    },
    img: ({ src, alt }: { src?: string; alt?: string }) => {
      const cleanedSrc = stripImageParams(src || '');
      const vaultPath = resolveAttachmentPath(cleanedSrc);
      const imageSrc = buildFileUrl(vaultPath);
      return (
        <img
          src={imageSrc}
          alt={alt || ''}
          loading="lazy"
          decoding="async"
          style={{ maxWidth: '100%', borderRadius: '6px', imageOrientation: 'from-image' }}
        />
      );
    },
  };

  const resolveAttachmentPath = (src: string) => {
    const normalized = resolveVaultPath(activePath, src);
    if (!normalized) return '';
    if (attachments.includes(normalized)) {
      return normalized;
    }
    const fileName = normalized.split('/').pop() || '';
    if (fileName) {
      const match = attachments.find((path) => path.endsWith(`/${fileName}`));
      if (match) {
        return match;
      }
    }
    return normalized;
  };

  useEffect(() => {
    loadRecent();
    loadTags();
  }, []);

  const loadRecent = async () => {
    try {
      const result = await apiClient.getRecent(10);
      setRecentPages(result.pages);
    } catch (error) {
      console.error('Failed to load recent pages:', error);
    } finally {
      setLoading(false);
    }
  };

  const runSearch = async (query: string) => {
    const trimmed = query.trim();
    if (!trimmed) {
      setSearchResults([]);
      return;
    }
    setSearchLoading(true);
    try {
      const result = await apiClient.search(trimmed);
      setSearchResults(result.results || []);
    } catch (err: any) {
      setError(err.message || 'Search failed');
    } finally {
      setSearchLoading(false);
    }
  };

  const loadTags = async () => {
    try {
      const result = await apiClient.getTags();
      const extracted = result.tags.map((item) => item.tag);
      setTags(extracted);
    } catch (err) {
      console.error('Failed to load tags:', err);
    }
  };

  const updateTagMatches = (text: string, cursor: number) => {
    const prefix = text.slice(0, cursor);
    const match = prefix.match(/(^|\s)@([\w-]*)$/);
    if (!match) {
      setTagQuery(null);
      setTagMatches([]);
      return;
    }
    const query = match[2] || '';
    const filtered = tags.filter((tag) => tag.startsWith(query)).slice(0, 6);
    setTagQuery(query);
    setTagMatches(filtered);
  };

  const cachePage = (path: string, local: string, base: string) => {
    localStorage.setItem(`${CACHE_PREFIX}${path}`, local);
    localStorage.setItem(`${SERVER_PREFIX}${path}`, base);
  };

  const acceptServerPage = (path: string, remote: { content: string; content_sha256: string }, local: string) => {
    contentRef.current = local;
    serverContentRef.current = remote.content;
    setContent(local);
    setServerContent(remote.content);
    setServerHash(remote.content_sha256);
    setConflict(false);
    cachePage(path, local, remote.content);
  };

  const openPage = async (path: string) => {
    if (!path || cameraOpen || imageBusy.current) return;
    const generation = ++pageGeneration.current;
    failedSave.current = null;
    setError('');
    setActivePath(path);
    setLoadingPage(true);
    setHydrating(true);
    setSaveStatus('idle');
    setServerContent(null);
    setServerHash(null);
    setConflict(false);
    setAttachments([]);
    setIsEditing(false);
    const cached = localStorage.getItem(`${CACHE_PREFIX}${path}`);
    const cachedServer = localStorage.getItem(`${SERVER_PREFIX}${path}`);
    contentRef.current = cached ?? '';
    serverContentRef.current = cachedServer;
    setContent(cached ?? '');
    try {
      const result = await apiClient.readPage(path, true);
      if (generation !== pageGeneration.current) return;
      const merged = reconcilePageContent(cached, cachedServer, result.content);
      if (merged.conflict) {
        setServerContent(cachedServer);
        setConflict(true);
        setSaveStatus('error');
      } else {
        acceptServerPage(path, result, merged.content);
      }
      try {
        const attachmentResult = await apiClient.listAttachments(path);
        if (generation !== pageGeneration.current) return;
        const attachmentPaths = (attachmentResult.attachments || []).map((item) => item.attachment_path);
        setAttachments(attachmentPaths);
      } catch (err) {
        console.error('Failed to load attachments:', err);
      }
    } catch (err: any) {
      if (generation !== pageGeneration.current) return;
      setServerContent(cachedServer);
      setError(err.message || 'Failed to load page');
    } finally {
      if (generation === pageGeneration.current) {
        setLoadingPage(false);
        setHydrating(false);
        requestAnimationFrame(() => {
          if (generation !== pageGeneration.current) return;
          contentTopRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' });
          editorRef.current?.focus();
        });
      }
    }
  };


  const applyWrap = (before: string, after: string) => {
    const textarea = editorRef.current;
    if (!textarea) return;
    const start = textarea.selectionStart || 0;
    const end = textarea.selectionEnd || 0;
    const selected = content.slice(start, end);
    const next = `${content.slice(0, start)}${before}${selected}${after}${content.slice(end)}`;
    setContent(next);
    const cursorStart = start + before.length;
    const cursorEnd = cursorStart + selected.length;
    requestAnimationFrame(() => {
      textarea.focus();
      textarea.setSelectionRange(cursorStart, cursorEnd);
    });
  };

  const insertAtCursor = (value: string) => {
    const textarea = editorRef.current;
    if (!textarea) return;
    const start = textarea.selectionStart || 0;
    const end = textarea.selectionEnd || 0;
    const next = `${content.slice(0, start)}${value}${content.slice(end)}`;
    setContent(next);
    const cursor = start + value.length;
    requestAnimationFrame(() => {
      textarea.focus();
      textarea.setSelectionRange(cursor, cursor);
    });
  };

  const handleTagInsert = (tag: string) => {
    const textarea = editorRef.current;
    if (!textarea) return;
    const cursor = textarea.selectionStart || 0;
    const prefix = content.slice(0, cursor);
    const match = prefix.match(/(^|\s)@([\w-]*)$/);
    if (!match) return;
    const replaceStart = cursor - (match[2].length + 1);
    const next = `${content.slice(0, replaceStart)}${tag}${content.slice(cursor)}`;
    setContent(next);
    const newCursor = replaceStart + tag.length;
    requestAnimationFrame(() => {
      textarea.focus();
      textarea.setSelectionRange(newCursor, newCursor);
    });
  };

  const savePage = async (force = false) => {
    if (!activePath || savingPage.current === pageGeneration.current) return;
    const generation = pageGeneration.current;
    const path = activePath;
    const draft = content;
    const base = serverContent;
    if (!force && (!hasPageEdits(draft, base) || !serverHash)) return;
    savingPage.current = generation;
    saveEpoch.current++;
    setError('');
    setSaveStatus('saving');
    try {
      const result = await apiClient.writePage(path, draft, force ? undefined : `sha256:${serverHash}`);
      if (generation !== pageGeneration.current) {
        // An older request must not overwrite a newer page's cache.
        if (localStorage.getItem(`${SERVER_PREFIX}${path}`) === base) {
          cachePage(path, localStorage.getItem(`${CACHE_PREFIX}${path}`) ?? draft, draft);
        }
        return;
      }
      cachePage(path, contentRef.current, draft);
      serverContentRef.current = draft;
      setServerContent(draft);
      setServerHash(result.content_sha256);
      setConflict(false);
      failedSave.current = null;
      setSaveStatus('saved');
    } catch (err) {
      if (generation !== pageGeneration.current) return;
      if (err instanceof APIError && err.status === 409) {
        try {
          const remote = await apiClient.readPage(path);
          if (generation !== pageGeneration.current) return;
          const local = contentRef.current;
          // A completed save or matching remote content is not a conflict.
          const merged = reconcilePageContent(local, remote.content === draft ? draft : base, remote.content);
          if (merged.conflict) {
            setConflict(true);
            setSaveStatus('error');
            return;
          }
          acceptServerPage(path, remote, merged.content);
          if (merged.content === remote.content) {
            failedSave.current = null;
            setSaveStatus('saved');
            return;
          }
          if (remote.content !== base) {
            failedSave.current = null;
            setSaveStatus('idle');
            return;
          }
        } catch (readError) {
          console.error('Failed to verify save conflict:', readError);
        }
      }
      if (generation !== pageGeneration.current) return;
      failedSave.current = { generation, content: draft };
      setError('Could not save the page. Your local edits are retained.');
      setSaveStatus('error');
    } finally {
      saveEpoch.current++;
      if (savingPage.current === generation) savingPage.current = null;
    }
  };

  useEffect(() => {
    contentRef.current = content;
    serverContentRef.current = serverContent;
  }, [content, serverContent]);

  useEffect(() => {
    if (!activePath || hydrating || loadingPage) return;
    if (serverContent === null) return;
    cachePage(activePath, content, serverContent);
    if (!hasPageEdits(content, serverContent)) return;
    if (conflict || !serverHash || saveStatus === 'saving') return;
    if (failedSave.current?.generation === pageGeneration.current && failedSave.current.content === content) return;
    updateTagMatches(content, editorRef.current?.selectionStart || 0);
    const generation = pageGeneration.current;
    saveTimeoutRef.current = window.setTimeout(() => {
      if (generation === pageGeneration.current) void savePage();
    }, 800);
    return () => {
      if (saveTimeoutRef.current !== null) window.clearTimeout(saveTimeoutRef.current);
    };
  }, [content, activePath, hydrating, loadingPage, conflict, serverContent, serverHash, saveStatus]);

  useEffect(() => {
    if (!activePath || hydrating || loadingPage) return;
    const generation = pageGeneration.current;
    let cancelled = false;
    let polling = false;
    const poll = async () => {
      if (polling || savingPage.current === generation) return;
      polling = true;
      const epoch = saveEpoch.current;
      try {
        const remote = await apiClient.readPage(activePath);
        if (cancelled || generation !== pageGeneration.current || epoch !== saveEpoch.current) return;
        const base = serverContentRef.current;
        const local = contentRef.current;
        if (remote.content === base && serverHash === remote.content_sha256 && !conflict) return;
        const merged = reconcilePageContent(base === null && local === '' ? null : local, base, remote.content);
        if (merged.conflict) {
          setConflict(true);
          setSaveStatus('error');
          return;
        }
        acceptServerPage(activePath, remote, merged.content);
        if (merged.content === remote.content) setSaveStatus('idle');
      } catch (err) {
        console.error('Polling failed:', err);
      } finally {
        polling = false;
      }
    };
    const intervalId = window.setInterval(poll, 5000);
    return () => {
      cancelled = true;
      window.clearInterval(intervalId);
    };
  }, [activePath, hydrating, loadingPage, serverHash, conflict]);

  const handleReloadFromServer = async () => {
    if (!activePath || savingPage.current === pageGeneration.current) return;
    const generation = pageGeneration.current;
    try {
      const remote = await apiClient.readPage(activePath);
      if (generation !== pageGeneration.current) return;
      acceptServerPage(activePath, remote, remote.content);
      failedSave.current = null;
      setError('');
      setSaveStatus('idle');
    } catch (err) {
      setError('Could not reload the server version.');
    }
  };

  const handleOverwriteServer = async () => {
    await savePage(true);
  };

  const toggleCheckboxLine = (lineIndex: number) => {
    const lines = content.split('\n');
    const line = lines[lineIndex] || '';
    const match = line.match(checkboxRegex);
    if (!match) return;
    const checked = match[1].toLowerCase() === 'x';
    lines[lineIndex] = line.replace(checkboxRegex, `(${checked ? ' ' : 'x'}) ${match[2]}`);
    setContent(lines.join('\n'));
  };

  const renderMarkdownBlocks = () => {
    if (!content.trim()) {
      return <ReactMarkdown components={markdownComponents}>*Empty page.*</ReactMarkdown>;
    }
    const transformWikiLinks = (text: string) => {
      return text.replace(/\[:([^\]|]+)\|([^\]]+)\]/g, (_match, target, label) => {
        const cleanedLabel = String(label).replace(/^:/, '');
        const targetPath = resolveWikiTarget(`:${target}`);
        return `[${cleanedLabel}](${targetPath})`;
      });
    };
    const blocks: React.ReactNode[] = [];
    const lines = content.split('\n');
    let buffer: string[] = [];
    const flushBuffer = (key: string) => {
      if (buffer.length === 0) return;
      blocks.push(
        <ReactMarkdown key={key} components={markdownComponents}>
          {transformWikiLinks(buffer.join('\n'))}
        </ReactMarkdown>
      );
      buffer = [];
    };
    lines.forEach((line, index) => {
      if (checkboxRegex.test(line)) {
        flushBuffer(`md-${index}`);
        const match = line.match(checkboxRegex);
        if (!match) return;
        const checked = match[1].toLowerCase() === 'x';
        blocks.push(
          <div
            key={`cb-${index}`}
            onDoubleClick={(event) => {
              event.stopPropagation();
              toggleCheckboxLine(index);
            }}
            style={{
              display: 'flex',
              alignItems: 'center',
              gap: '10px',
              padding: '6px 0',
              cursor: 'pointer'
            }}
            title="Double tap to toggle"
          >
            <span style={{
              width: '18px',
              height: '18px',
              border: '1px solid #bbb',
              borderRadius: '4px',
              display: 'inline-flex',
              alignItems: 'center',
              justifyContent: 'center',
              fontSize: '12px',
              fontWeight: 600
            }}>
              {checked ? 'x' : ''}
            </span>
            <span>{match[2]}</span>
          </div>
        );
      } else {
        buffer.push(line);
      }
    });
    flushBuffer(`md-${lines.length}`);
    return blocks;
  };

  return (
    <div style={{ padding: 0, width: '100%', minHeight: '100vh', boxSizing: 'border-box' }}>
      {cameraOpen && (
        <CameraCapture
          stream={cameraStream}
          error={cameraError}
          onCapture={handleCameraPhoto}
          onClose={closeCamera}
          onChoosePhoto={() => { closeCamera(); imageInputRef.current?.click(); }}
        />
      )}
      <input
        ref={imageInputRef}
        type="file"
        accept="image/*"
        multiple
        style={{ display: 'none' }}
        onChange={handleImagesSelected}
      />
      <input
        ref={micInputRef}
        type="file"
        accept="audio/*"
        capture="user"
        style={{ display: 'none' }}
        onChange={handleAudioSelected}
      />
      <div style={{ display: 'flex', alignItems: 'center', gap: '8px', padding: '8px 12px', borderBottom: '1px solid #ddd' }}>
        <label htmlFor="vault-switcher" style={{ fontWeight: 600 }}>Vault</label>
        <select
          id="vault-switcher"
          value={activeVault.path}
          onChange={(event) => {
            const path = event.target.value;
            if (!path) {
              leaveVault(onChooseVault);
              return;
            }
            const vault = knownVaults.find((entry) => entry.path === path);
            if (vault && vault.path !== activeVault.path) leaveVault(() => onSwitchVault(vault));
          }}
          style={{ flex: 1, minWidth: 0, minHeight: '44px', padding: '8px', fontSize: '16px', borderRadius: '4px' }}
        >
          {!knownVaults.some((vault) => vault.path === activeVault.path) && <option value={activeVault.path}>{activeVault.name}</option>}
          {knownVaults.map((vault) => <option key={vault.path} value={vault.path}>{vault.name}</option>)}
          <option value="">Choose another vault…</option>
        </select>
      </div>
      <nav style={{
        display: 'grid',
        gridTemplateColumns: '1fr auto 1fr',
        alignItems: 'center',
        gap: '12px',
        padding: '12px 0',
        borderBottom: '1px solid #ddd'
      }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: '10px', justifySelf: 'start' }}>
          {headerLeft}
          <button
            title="Create new page"
            onClick={handleCreateNewPage}
            style={{
              background: 'none',
              border: 'none',
              padding: 0,
              marginLeft: '6px',
              cursor: 'pointer',
              display: 'flex',
              alignItems: 'center',
            }}
          >
            <img src={addPageIcon} alt="Add page" style={{ width: 24, height: 24 }} />
          </button>
        </div>
        <div style={{
          justifySelf: 'center',
          fontWeight: 600,
          textAlign: 'center'
        }}>
          {pageName || 'No page selected'}
        </div>
        <div style={{ justifySelf: 'end' }}>
          {onLogout && (
            <button
              onClick={() => leaveVault(onLogout)}
              style={{
                padding: '8px 14px',
                backgroundColor: '#222',
                color: '#fff',
                border: 'none',
                borderRadius: '4px',
                cursor: 'pointer'
              }}
            >
              Logout
            </button>
          )}
        </div>
      </nav>
      {error && (
        <div style={{
          marginTop: '16px',
          padding: '12px',
          backgroundColor: '#fee',
          color: '#900',
          borderRadius: '6px'
        }}>
          {error}
        </div>
      )}
      {isRecordingAudio && (
        <div style={{
          position: 'fixed',
          top: 0,
          left: 0,
          right: 0,
          bottom: 0,
          backgroundColor: 'rgba(0,0,0,0.5)',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          zIndex: 9999
        }}>
          <style>
            {`@keyframes audioRecordBar {
                0% { height: 8px; }
                50% { height: 24px; }
                100% { height: 8px; }
              }`}
          </style>
          <div style={{
            background: '#fff',
            padding: '16px',
            borderRadius: '10px',
            boxShadow: '0 10px 30px rgba(0,0,0,0.2)',
            width: '320px',
            maxWidth: '90%',
            display: 'flex',
            flexDirection: 'column',
            gap: '12px'
          }}>
            <div style={{ fontWeight: 700 }}>Recording…</div>
              <div style={{ display: 'flex', alignItems: 'center', gap: '6px', height: '28px' }}>
                {[0,1,2,3,4].map((i) => (
                  <div key={i} style={{
                    width: '6px',
                    background: '#dc2626',
                    borderRadius: '3px',
                    animation: isRecordingPaused ? 'none' : `audioRecordBar 0.8s ease-in-out ${i * 0.1}s infinite`,
                    height: '12px'
                  }} />
                ))}
              </div>
            <div style={{ fontSize: '14px', color: '#111' }}>{recordElapsed}s</div>
            <div style={{ display: 'flex', gap: '8px', justifyContent: 'flex-end' }}>
              <button
                type="button"
                style={toolbarButtonStyle}
                onClick={isRecordingPaused ? resumeAudioRecording : pauseAudioRecording}
              >
                {isRecordingPaused ? 'Resume' : 'Pause'}
              </button>
              <button type="button" style={toolbarButtonStyle} onClick={stopAudioRecording}>
                Stop
              </button>
            </div>
          </div>
        </div>
      )}
      {audioPlayback && (
        <div style={{
          position: 'fixed',
          top: 0,
          left: 0,
          right: 0,
          bottom: 0,
          backgroundColor: 'rgba(0,0,0,0.5)',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          zIndex: 9999
        }}>
          <style>
            {`@keyframes audioBar {
                0% { height: 8px; }
                50% { height: 20px; }
                100% { height: 8px; }
              }`}
          </style>
          <div style={{
            background: '#fff',
            padding: '16px',
            borderRadius: '10px',
            boxShadow: '0 10px 30px rgba(0,0,0,0.2)',
            width: '320px',
            maxWidth: '90%',
            display: 'flex',
            flexDirection: 'column',
            gap: '12px'
          }}>
            <div style={{ fontWeight: 700 }}>{audioPlayback.label || 'Audio'}</div>
            <div style={{ display: 'flex', alignItems: 'center', gap: '6px', height: '24px' }}>
              {[0,1,2,3,4].map((i) => (
                <div key={i} style={{
                  width: '6px',
                  background: '#2563eb',
                  borderRadius: '3px',
                  animation: audioPlayback.playing ? `audioBar 0.9s ease-in-out ${i * 0.1}s infinite` : 'none',
                  height: '12px'
                }} />
              ))}
            </div>
            <div style={{
              height: '6px',
              borderRadius: '4px',
              background: '#e5e7eb',
              overflow: 'hidden'
            }}>
              <div style={{
                width: `${audioPlayback.duration ? Math.min(100, (audioPlayback.current / audioPlayback.duration) * 100) : 0}%`,
                height: '100%',
                background: '#2563eb',
                transition: 'width 0.1s linear'
              }} />
            </div>
            <input
              type="range"
              min={0}
              max={audioPlayback.duration || 0}
              step={0.1}
              value={audioPlayback.current}
              onChange={(e) => {
                const next = Number(e.target.value);
                const audio = audioElementRef.current;
                if (audio && !Number.isNaN(next)) {
                  audio.currentTime = next;
                  setAudioPlayback((prev) => prev ? { ...prev, current: next } : prev);
                }
              }}
            />
            <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: '13px', color: '#374151' }}>
              <span>{Math.floor(audioPlayback.current)}s</span>
              <span>{audioPlayback.duration ? Math.floor(audioPlayback.duration) : 0}s</span>
            </div>
            <div style={{ display: 'flex', gap: '8px', justifyContent: 'flex-end' }}>
              <button type="button" style={toolbarButtonStyle} onClick={toggleAudioPlayback}>
                {audioPlayback.playing ? 'Pause' : 'Play'}
              </button>
              <button type="button" style={toolbarButtonStyle} onClick={stopAudioPlayback}>
                Stop
              </button>
            </div>
          </div>
        </div>
      )}

      <section style={{ marginTop: '24px' }}>
        <div style={{ marginBottom: '12px' }}>
          <input
            type="search"
            value={searchQuery}
            onChange={(e) => {
              const next = e.target.value;
              setSearchQuery(next);
              runSearch(next);
            }}
            placeholder="Search pages..."
            style={{
              width: '100%',
              padding: '10px',
              fontSize: '16px',
              border: '1px solid #ddd',
              borderRadius: '4px'
            }}
          />
        </div>

        <section style={{ marginTop: '16px' }}>
          <h2>Search Results</h2>
          
          {searchQuery.trim() ? (
            searchLoading ? (
              <p>Searching...</p>
            ) : searchResults.length > 0 ? (
              <ul style={{ listStyle: 'none', padding: 0 }}>
                {searchResults.map((page) => (
                  <li
                    key={page.path || page.page_id}
                    onClick={() => openPage(page.path)}
                    style={{ 
                      padding: '12px', 
                      marginBottom: '8px',
                      border: '1px solid #ddd',
                      borderRadius: '4px',
                      cursor: 'pointer'
                    }}
                  >
                    <div style={{ fontWeight: 'bold' }}>{page.title || formatPagePath(page.path)}</div>
                    <div style={{ fontSize: '14px', color: '#666' }}>
                      {formatPagePath(page.path)}
                    </div>
                  </li>
                ))}
              </ul>
            ) : (
              <p>No matching pages</p>
            )
          ) : (
            <p>Start typing to search.</p>
          )}
        </section>

        {activePath ? (
          <div style={{
            border: '1px solid #ddd',
            borderRadius: '8px',
            padding: '12px',
            marginTop: '16px'
          }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <div style={{ fontWeight: 600 }}>{formatPagePath(activePath) || activePath}</div>
              <div style={{ fontSize: '13px', color: '#666' }}>
                {isAttachingImage
                  ? 'Attaching photo…'
                  : loadingPage
                  ? 'Loading...'
                  : serverContent !== null && serverContent !== content
                    ? 'Syncing'
                    : saveStatus === 'saving'
                      ? 'Saving...'
                      : saveStatus === 'saved'
                        ? 'Saved'
                        : saveStatus === 'error'
                          ? 'Save failed'
                          : 'Idle'}
              </div>
            </div>
            <div style={{ display: 'flex', gap: '8px', marginTop: '10px' }}>
              <button
                type="button"
                style={{
                  padding: '6px 10px',
                  border: '1px solid #222',
                  borderRadius: '6px',
                  backgroundColor: isEditing ? '#f2f2f2' : '#222',
                  color: isEditing ? '#222' : '#fff',
                  cursor: 'pointer'
                }}
                onClick={() => setIsEditing(false)}
              >
                Read
              </button>
              <button
                type="button"
                style={{
                  padding: '6px 10px',
                  border: '1px solid #222',
                  borderRadius: '6px',
                  backgroundColor: isEditing ? '#222' : '#f2f2f2',
                  color: isEditing ? '#fff' : '#222',
                  cursor: 'pointer'
                }}
                onClick={() => setIsEditing(true)}
              >
                Edit
              </button>
            </div>
            <div ref={contentTopRef} />
            {conflict && (
              <div style={{
                marginTop: '8px',
                padding: '10px',
                backgroundColor: '#fdecea',
                borderRadius: '6px',
                color: '#611a15'
              }}>
                <div style={{ marginBottom: '8px' }}>
                  Server has a newer version. Reload to sync or overwrite with your local copy.
                </div>
                <div style={{ display: 'flex', gap: '8px', flexWrap: 'wrap' }}>
                  <button
                    type="button"
                    style={toolbarButtonStyle}
                    onClick={handleReloadFromServer}
                    disabled={saveStatus === 'saving'}
                  >
                    Reload server version
                  </button>
                  <button
                    type="button"
                    style={toolbarButtonStyle}
                    onClick={handleOverwriteServer}
                    disabled={saveStatus === 'saving'}
                  >
                    Overwrite with local
                  </button>
                </div>
              </div>
            )}
            {audioSupportError && (
              <div style={{
                marginTop: '8px',
                padding: '10px',
                backgroundColor: '#fff4e5',
                borderRadius: '6px',
                border: '1px solid #f0c36d',
                color: '#7a4b00'
              }}>
                {audioSupportError}
              </div>
            )}
            {!isEditing ? (
              <div
                onDoubleClick={() => setIsEditing(true)}
                style={{
                marginTop: '12px',
                padding: '12px',
                border: '1px solid #eee',
                borderRadius: '6px',
                backgroundColor: '#0f1115',
                color: '#f2f2f2'
              }}>
                {renderMarkdownBlocks()}
              </div>
            ) : (
              <>
                <div style={{ display: 'flex', flexWrap: 'wrap', gap: '6px', marginTop: '12px' }}>
                  <button type="button" style={toolbarButtonStyle} onClick={() => applyWrap('**', '**')} aria-label="Bold">
                    <img src={boldIcon} alt="" style={toolbarIconStyle} />
                  </button>
                  <button type="button" style={toolbarButtonStyle} onClick={() => applyWrap('_', '_')} aria-label="Italic">
                    <img src={italicIcon} alt="" style={toolbarIconStyle} />
                  </button>
                  <button type="button" style={toolbarButtonStyle} onClick={() => applyWrap('[', '](url)')} aria-label="Link">
                    <img src={linkIcon} alt="" style={toolbarIconStyle} />
                  </button>
                  <button type="button" style={toolbarButtonStyle} onClick={() => insertAtCursor('( ) ')} aria-label="Checkbox">
                    <img src={checkboxIcon} alt="" style={toolbarIconStyle} />
                  </button>
                  <button type="button" style={toolbarButtonStyle} onClick={() => applyWrap('[[', ']]')} aria-label="Wiki link">
                    <img src={mindmapIcon} alt="" style={toolbarIconStyle} />
                  </button>
                  <button type="button" style={toolbarButtonStyle} onClick={handleImageButtonClick} disabled={isAttachingImage} aria-label="Choose image">
                    <img src={addImageIcon} alt="" style={toolbarIconStyle} />
                  </button>
                  <button type="button" style={toolbarButtonStyle} onClick={handleCameraButtonClick} disabled={isAttachingImage} aria-label="Take photo">
                    <img src={cameraIcon} alt="" style={toolbarIconStyle} />
                  </button>
                  <button type="button" style={toolbarButtonStyle} onClick={handleMicButtonClick}>
                    <img src={microphoneIcon} alt="" style={toolbarIconStyle} />
                  </button>
                </div>
                <textarea
                  ref={editorRef}
                  value={content}
                  onChange={(e) => {
                    setContent(e.target.value);
                    updateTagMatches(e.target.value, e.target.selectionStart || 0);
                  }}
                  onClick={(e) => updateTagMatches(e.currentTarget.value, e.currentTarget.selectionStart || 0)}
                  onKeyUp={(e) => updateTagMatches((e.target as HTMLTextAreaElement).value, (e.target as HTMLTextAreaElement).selectionStart || 0)}
                  rows={16}
                  style={{
                    width: '100%',
                    marginTop: '12px',
                    padding: '12px',
                    fontSize: '15px',
                    lineHeight: 1.5,
                    borderRadius: '6px',
                    border: '1px solid #222',
                    fontFamily: 'inherit',
                    backgroundColor: '#0f1115',
                    color: '#f2f2f2'
                  }}
                />
                {tagMatches.length > 0 && tagQuery !== null && (
                  <div style={{
                    marginTop: '8px',
                    display: 'flex',
                    flexWrap: 'wrap',
                    gap: '6px'
                  }}>
                    {tagMatches.map((tag) => (
                      <button
                        key={tag}
                        type="button"
                        onClick={() => handleTagInsert(`@${tag}`)}
                        style={{
                          padding: '6px 10px',
                          borderRadius: '14px',
                          border: '1px solid #ddd',
                          backgroundColor: '#f8f9fa',
                          cursor: 'pointer'
                        }}
                      >
                        @{tag}
                      </button>
                    ))}
                  </div>
                )}
              </>
            )}
          </div>
        ) : (
          <div style={{ textAlign: 'center', margin: '32px 0' }}>
            <p style={{ color: '#666', marginBottom: '18px' }}>No page loaded. Create a new page to get started.</p>
            <button
              type="button"
              onClick={handleCreateNewPage}
              style={{
                display: 'inline-flex',
                alignItems: 'center',
                gap: '8px',
                padding: '10px 18px',
                fontSize: '16px',
                backgroundColor: '#222',
                color: '#fff',
                border: 'none',
                borderRadius: '6px',
                cursor: 'pointer',
                boxShadow: '0 2px 8px rgba(0,0,0,0.07)'
              }}
            >
              <img src={addPageIcon} alt="Add page" style={{ width: 22, height: 22 }} />
              Create New Page
            </button>
          </div>
        )}

        <section style={{ marginTop: '16px' }}>
          <h2>Recent Pages</h2>
          
          {loading ? (
            <p>Loading...</p>
          ) : recentPages.length > 0 ? (
            <ul style={{ listStyle: 'none', padding: 0 }}>
              {recentPages.map((page) => (
                <li
                  key={page.page_id}
                  onClick={() => openPage(page.path)}
                  style={{ 
                  padding: '12px', 
                  marginBottom: '8px',
                  border: '1px solid #ddd',
                  borderRadius: '4px',
                  cursor: 'pointer'
                }}>
                  <div style={{ fontWeight: 'bold' }}>{page.title || formatPagePath(page.path)}</div>
                  <div style={{ fontSize: '14px', color: '#666' }}>
                    {formatPagePath(page.path)} • Rev {page.rev}
                  </div>
                </li>
              ))}
            </ul>
          ) : (
            <p>No pages yet</p>
          )}
        </section>
      </section>
    </div>
  );
};

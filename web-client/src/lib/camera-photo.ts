export function photoDimensions(width: number, height: number, maxDimension = 960) {
  if (width <= 0 || height <= 0) throw new Error('The camera preview is not ready.');
  const scale = Math.min(1, maxDimension / Math.max(width, height));
  return {
    width: Math.max(1, Math.round(width * scale)),
    height: Math.max(1, Math.round(height * scale)),
  };
}

export async function captureVideoPhoto(video: HTMLVideoElement): Promise<File> {
  const dimensions = photoDimensions(video.videoWidth, video.videoHeight);
  const canvas = document.createElement('canvas');
  canvas.width = dimensions.width;
  canvas.height = dimensions.height;
  try {
    const context = canvas.getContext('2d');
    if (!context) throw new Error('Could not capture a camera frame.');
    context.drawImage(video, 0, 0, canvas.width, canvas.height);
    const blob = await new Promise<Blob | null>((resolve) => canvas.toBlob(resolve, 'image/jpeg', 0.8));
    if (!blob) throw new Error('Could not encode the photo. Please try again.');
    return new File([blob], `photo-${Date.now()}.jpg`, { type: 'image/jpeg' });
  } finally {
    canvas.width = 1;
    canvas.height = 1;
  }
}

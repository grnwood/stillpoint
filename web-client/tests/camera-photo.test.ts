import { test } from 'node:test';
import assert from 'node:assert/strict';
import { captureVideoPhoto, photoDimensions } from '../src/lib/camera-photo.ts';

test('camera frames are bounded and retain their aspect ratio', () => {
  assert.deepEqual(photoDimensions(4000, 3000), { width: 960, height: 720 });
  assert.deepEqual(photoDimensions(3000, 4000), { width: 720, height: 960 });
  assert.deepEqual(photoDimensions(640, 480), { width: 640, height: 480 });
  assert.throws(() => photoDimensions(0, 0), /not ready/);
});

test('capture allocates only the reduced canvas and returns a JPEG file', async () => {
  const video = { videoWidth: 4000, videoHeight: 3000 } as HTMLVideoElement;
  let drawn: number[] = [];
  let encoded: [string | undefined, number | undefined] | undefined;
  const canvas = {
    width: 0,
    height: 0,
    getContext: () => ({ drawImage: (_video: HTMLVideoElement, ...args: number[]) => { drawn = args; } }),
    toBlob: (callback: (blob: Blob) => void, type?: string, quality?: number) => {
      assert.equal(canvas.width, 960);
      assert.equal(canvas.height, 720);
      encoded = [type, quality];
      callback(new Blob(['photo'], { type }));
    },
  };
  const originalDocument = globalThis.document;
  Object.defineProperty(globalThis, 'document', { configurable: true, value: { createElement: () => canvas } });
  try {
    const file = await captureVideoPhoto(video);
    assert.deepEqual(drawn, [0, 0, 960, 720]);
    assert.deepEqual(encoded, ['image/jpeg', 0.8]);
    assert.equal(file.type, 'image/jpeg');
    assert.match(file.name, /^photo-\d+\.jpg$/);
    assert.equal(canvas.width, 1);
    assert.equal(canvas.height, 1);
  } finally {
    Object.defineProperty(globalThis, 'document', { configurable: true, value: originalDocument });
  }
});

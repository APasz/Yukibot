// @vitest-environment jsdom
import { expect, it, vi } from 'vitest';
import { readArchive } from './requests';

const tag = '"archive"';
function firstPart(etag = tag) {
  return new Response('abc', {
    headers: { etag, 'Content-Disposition': 'attachment', 'Content-Length': '6' },
  });
}

function remainder(range = 'bytes 3-5/6', etag = tag, body = 'def') {
  return new Response(body, { status: 206, headers: { etag, 'Content-Range': range } });
}

it('resumes a short archive at the exact byte boundary', async () => {
  const resume = vi.fn(async () => remainder());
  const initial = firstPart();
  initial.headers.set('x-transfer-id', 'owned-transfer');
  const blob = await readArchive(initial, resume);
  expect(await blob.text()).toBe('abcdef');
  expect(resume).toHaveBeenCalledExactlyOnceWith({
    Range: 'bytes=3-',
    'If-Range': tag,
    'X-Transfer-Id': 'owned-transfer',
  });
});

it('uses the range total after a dropped connection with no initial size', async () => {
  function interrupted() {
    const stream = new ReadableStream<Uint8Array>({
      start(controller) {
        controller.enqueue(new TextEncoder().encode('abc'));
      },
      pull(controller) {
        controller.error(new Error('Disconnected'));
      },
    });
    return new Response(stream, { headers: { etag: tag, 'Content-Disposition': 'attachment' } });
  }
  const blob = await readArchive(interrupted(), async () => remainder());
  expect(await blob.text()).toBe('abcdef');
  await expect(
    readArchive(interrupted(), async () => remainder(undefined, tag, 'd')),
  ).rejects.toThrow('Incomplete');
});

it.each([
  ['changed validator', remainder(undefined, '"other"')],
  ['changed size', remainder('bytes 3-5/7')],
  ['wrong offset', remainder('bytes 2-5/6')],
  ['partial remainder', remainder('bytes 3-4/6')],
  ['restarted response', firstPart()],
] as const)('rejects a %s on resume', async (_, response) => {
  await expect(readArchive(firstPart(), async () => response)).rejects.toMatchObject({
    status: 412,
  });
});

it('does not retry twice or combine bytes under a weak validator', async () => {
  const resume = vi.fn(async () => remainder(undefined, tag, 'd'));
  await expect(readArchive(firstPart('W/' + tag), resume)).rejects.toThrow('Incomplete');
  expect(resume).not.toHaveBeenCalled();
  await expect(readArchive(firstPart(), resume)).rejects.toThrow('Incomplete');
  expect(resume).toHaveBeenCalledTimes(1);
});

it('does not save a login page or an unsolicited range as an archive', async () => {
  for (const reply of [new Response('<html>'), remainder()]) {
    await expect(readArchive(reply, vi.fn())).rejects.toThrow('Expected a mod archive');
  }
});

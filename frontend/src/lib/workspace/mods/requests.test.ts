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

it.each(['"unterminated', '"one", "two"', '"has spaces"'])(
  'does not resume an archive with a malformed validator %s',
  async (etag) => {
    const resume = vi.fn();
    await expect(readArchive(firstPart(etag), resume)).rejects.toThrow('Incomplete');
    expect(resume).not.toHaveBeenCalled();
  },
);

it('does not compare decoded bytes with a compressed length or append a compressed range', async () => {
  const decoded = firstPart();
  decoded.headers.set('Content-Encoding', 'gzip');
  const resume = vi.fn();
  expect(await (await readArchive(decoded, resume)).text()).toBe('abc');
  expect(resume).not.toHaveBeenCalled();
  const next = remainder();
  next.headers.set('Content-Encoding', 'br');
  await expect(readArchive(firstPart(), async () => next)).rejects.toMatchObject({ status: 412 });
});

it('does not save a login page or an unsolicited range as an archive', async () => {
  const partial = firstPart();
  partial.headers.set('Content-Range', 'bytes 0-2/6');
  for (const reply of [new Response('<html>'), remainder(), partial]) {
    await expect(readArchive(reply, vi.fn())).rejects.toThrow('Expected a mod archive');
  }
});

it.each(['0', 'invalid', '2', '9007199254740992'])(
  'rejects inconsistent archive length %s without a retry',
  async (length) => {
    const initial = firstPart();
    initial.headers.set('Content-Length', length);
    const resume = vi.fn();
    await expect(readArchive(initial, resume)).rejects.toThrow(/length/i);
    expect(resume).not.toHaveBeenCalled();
  },
);

it('checks the declared remainder length before accepting a resumed archive', async () => {
  const next = remainder();
  next.headers.set('Content-Length', '4');
  await expect(readArchive(firstPart(), async () => next)).rejects.toMatchObject({ status: 412 });
});

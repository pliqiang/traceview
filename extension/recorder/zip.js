// 极简 ZIP 打包器：优先 CompressionStream deflate（method 8），不可用时回退 STORE（method 0）。
//
// 为什么自己写而不是引一个库：manifest v3 的 service worker 里没有 Node 的
// zlib，而引入 JSZip 之类的库会让扩展体积翻几倍。这里只需要「把几个
// Uint8Array 打成一个 zip」，规范里对应的结构不到 120 行。
//
// 只支持 ASCII 文件名 —— trace.zip 内部条目名（`trace.trace` /
// `trace.network` / `resources/{sha1}`）都是 ASCII。

const CRC_TABLE = (() => {
  const table = new Uint32Array(256);
  for (let i = 0; i < 256; i++) {
    let c = i;
    for (let k = 0; k < 8; k++) {
      c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
    }
    table[i] = c >>> 0;
  }
  return table;
})();

export function crc32(data) {
  let crc = 0xffffffff;
  for (let i = 0; i < data.length; i++) {
    crc = CRC_TABLE[(crc ^ data[i]) & 0xff] ^ (crc >>> 8);
  }
  return (crc ^ 0xffffffff) >>> 0;
}

async function deflateRaw(data) {
  if (typeof CompressionStream === "undefined") return null;
  try {
    const stream = new Blob([data]).stream().pipeThrough(new CompressionStream("deflate-raw"));
    const buf = await new Response(stream).arrayBuffer();
    return new Uint8Array(buf);
  } catch {
    return null;
  }
}

function u16(view, offset, value) {
  view.setUint16(offset, value & 0xffff, true);
}

function u32(view, offset, value) {
  view.setUint32(offset, value >>> 0, true);
}

// DOS 时间格式（zip 规范要求）
function dosDateTime(date) {
  const time = (date.getHours() << 11) | (date.getMinutes() << 5) | (date.getSeconds() >> 1);
  const day = ((date.getFullYear() - 1980) << 9) | ((date.getMonth() + 1) << 5) | date.getDate();
  return { time, day };
}

/** files: [{ name: string, data: Uint8Array }] -> Blob (application/zip) */
export async function buildZip(files) {
  const now = dosDateTime(new Date());
  const parts = [];
  const entries = [];
  let offset = 0;

  for (const f of files) {
    const nameBytes = new TextEncoder().encode(f.name);
    const crc = crc32(f.data);
    let method = 0;
    let payload = f.data;
    const deflated = await deflateRaw(f.data);
    if (deflated && deflated.length < f.data.length) {
      method = 8;
      payload = deflated;
    }

    const lh = new DataView(new ArrayBuffer(30));
    u32(lh, 0, 0x04034b50);
    u16(lh, 4, 20);
    u16(lh, 6, 0);
    u16(lh, 8, method);
    u16(lh, 10, now.time);
    u16(lh, 12, now.day);
    u32(lh, 14, crc);
    u32(lh, 18, payload.length);
    u32(lh, 22, f.data.length);
    u16(lh, 26, nameBytes.length);
    u16(lh, 28, 0);

    parts.push(new Uint8Array(lh.buffer), nameBytes, payload);
    entries.push({ nameBytes, crc, method, csize: payload.length, usize: f.data.length, offset });
    offset += 30 + nameBytes.length + payload.length;
  }

  const centralStart = offset;
  let centralSize = 0;
  for (const e of entries) {
    const cd = new DataView(new ArrayBuffer(46));
    u32(cd, 0, 0x02014b50);
    u16(cd, 4, 20);
    u16(cd, 6, 20);
    u16(cd, 8, 0);
    u16(cd, 10, e.method);
    u16(cd, 12, now.time);
    u16(cd, 14, now.day);
    u32(cd, 16, e.crc);
    u32(cd, 20, e.csize);
    u32(cd, 24, e.usize);
    u16(cd, 28, e.nameBytes.length);
    u32(cd, 42, e.offset);
    parts.push(new Uint8Array(cd.buffer), e.nameBytes);
    centralSize += 46 + e.nameBytes.length;
  }

  const eocd = new DataView(new ArrayBuffer(22));
  u32(eocd, 0, 0x06054b50);
  u16(eocd, 8, entries.length);
  u16(eocd, 10, entries.length);
  u32(eocd, 12, centralSize);
  u32(eocd, 16, centralStart);
  parts.push(new Uint8Array(eocd.buffer));

  return new Blob(parts, { type: "application/zip" });
}

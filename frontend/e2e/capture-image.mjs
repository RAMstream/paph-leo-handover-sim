import { createHash } from 'node:crypto';
import { join } from 'node:path';

export async function captureImage(page, outputDir, key, identity = {}) {
  const path = `${key}.png`;
  const png = await page.screenshot({path: join(outputDir, path), animations: 'disabled'});
  return {path, sha256: createHash('sha256').update(png).digest('hex'),
    width: png.readUInt32BE(16), height: png.readUInt32BE(20), ...identity};
}

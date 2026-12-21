import fs from 'node:fs';
import path from 'node:path';
import { pathToFileURL } from 'node:url';

// Only consider direct children of an explicit, private capture root. Use
// fixed names and directory entries, never paths supplied by report.json.
export function prune(root, apply = false, now = Date.now()) {
  if (!fs.lstatSync(root).isDirectory())
    throw new Error('Expected a real directory');
  let count = 0;
  for (const entry of fs.readdirSync(root, { withFileTypes: true })) {
    if (!entry.isDirectory()) continue;
    const dir = path.join(root, entry.name);
    const files = [];
    const dirs = [];
    const known = fs.readdirSync(dir, { withFileTypes: true }).every((item) => {
      const target = path.join(dir, item.name);
      if (
        item.isFile() &&
        [
          'report.json',
          'filmstrip.jpg',
          'index.html',
          'recording.webm',
        ].includes(item.name)
      ) {
        files.push(target);
        return true;
      }
      if (!item.isDirectory() || !['frames', 'screenshots'].includes(item.name))
        return false;
      dirs.push(target);
      const pattern = item.name === 'frames' ? /^\d{5}\.jpg$/ : /^\d{5}\.png$/;
      return fs.readdirSync(target, { withFileTypes: true }).every((image) => {
        if (!image.isFile() || !pattern.test(image.name)) return false;
        files.push(path.join(target, image.name));
        return true;
      });
    });
    const reportFile = path.join(dir, 'report.json');
    if (
      !known ||
      dirs.length !== 2 ||
      !files.includes(reportFile) ||
      fs.statSync(reportFile).size > 16 * 1024 * 1024
    )
      continue;
    let report;
    try {
      report = JSON.parse(fs.readFileSync(reportFile, 'utf8'));
    } catch {
      continue;
    }
    if (report?.generator !== 'visual-review/v1') continue;
    const expires = Date.parse(report.expiresAt);
    if (!(
      expires <= now && expires - Date.parse(report.startedAt) === 7 * 86400000
    ))
      continue;
    if (apply) {
      for (const file of files) if (file !== reportFile) fs.unlinkSync(file);
      for (const folder of dirs) fs.rmdirSync(folder);
      fs.unlinkSync(reportFile);
      fs.rmdirSync(dir);
    }
    count++;
  }
  return count;
}

if (
  process.argv[1] &&
  import.meta.url === pathToFileURL(process.argv[1]).href
) {
  const [root, flag, ...extra] = process.argv.slice(2);
  try {
    if (!root || extra.length || (flag && flag !== '--apply'))
      throw new Error('usage');
    console.log(
      prune(root, flag === '--apply'),
      flag
        ? 'expired captures removed'
        : 'expired captures eligible for removal'
    );
  } catch {
    console.error(
      'Check private capture root, permissions and arguments. Inspect leftovers after failures.'
    );
    process.exitCode = 1;
  }
}

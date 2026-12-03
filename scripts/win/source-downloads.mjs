// Resolve source downloads from upstream metadata/listings, never guessed filenames.
// Called by build-app.py with versions from that build's interpreter.
const versions = JSON.parse(process.argv[2]);

async function get(url) {
  const response = await fetch(url, {signal: AbortSignal.timeout(60000)});
  if (!response.ok) throw new Error(`${url}: HTTP ${response.status}`);
  return response;
}

async function sdist(project, version) {
  const evidence = `https://pypi.org/pypi/${project}/${version}/json`;
  const metadata = await (await get(evidence)).json();
  const files = metadata.urls.filter(file => file.packagetype === 'sdist');
  if (files.length !== 1) throw new Error(`Expected one ${project} ${version} sdist`);
  return {component: project, version, url: files[0].url,
    sha256: files[0].digests.sha256, evidence};
}

async function archive(component, version, directories, filename) {
  for (const directory of directories) {
    const response = await fetch(directory, {signal: AbortSignal.timeout(60000)});
    if (response.status === 404) continue;
    if (!response.ok) throw new Error(`${directory}: HTTP ${response.status}`);
    const listing = await response.text();
    const names = [...listing.matchAll(/href="([^"]+)"/g)].map(match => match[1]);
    const name = names.find(name => filename.test(name));
    if (name) return {component, version, url: new URL(name, directory).href, evidence: directory};
  }
  throw new Error(`No official ${component} ${version} source archive in the checked listings`);
}

const escaped = value => value.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
const results = [await sdist('PyMuPDF', versions.PyMuPDF),
  await sdist('PyInstaller', versions.PyInstaller)];
for (const version of new Set([versions.PySide6, versions.shiboken6])) {
  results.push(await archive('PySide6 / shiboken6', version,
    [`https://download.qt.io/official_releases/QtForPython/pyside6/PySide6-${version}-src/`],
    new RegExp(`^pyside-setup-everywhere-src-${escaped(version)}\\.tar\\.xz$`)));
}
const qtRoot = `https://download.qt.io/official_releases/qt/${versions.Qt.split('.').slice(0, 2).join('.')}/${versions.Qt}/`;
results.push(await archive('Qt', versions.Qt, [qtRoot + 'src/', qtRoot + 'single/'],
  new RegExp(`^qt-everywhere-src-${escaped(versions.Qt)}\\.tar\\.xz$`)));
const releaseSource = `https://github.com/InxlingGamer/NspireAI/tree/v${versions.NspireAI}`;
const releaseResponse = await fetch(releaseSource, {signal: AbortSignal.timeout(60000)});
results.push({component: 'NspireAI', version: versions.NspireAI, url: releaseSource,
  evidence: releaseSource, httpStatus: releaseResponse.status});
console.log(JSON.stringify(results, null, 2));

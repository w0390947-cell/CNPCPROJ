export async function download(
  name: string,
  content: string,
  type = 'application/json',
) {
  const blob = new Blob([content], { type });
  const hash = await crypto.subtle.digest('SHA-256', await blob.arrayBuffer());
  const digest = Array.from(new Uint8Array(hash), (n) =>
    n.toString(16).padStart(2, '0'),
  ).join('');
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = name.replace(
    /(\.[^.]+)?$/,
    (_, ext) => '-' + digest + (ext ?? ''),
  );
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

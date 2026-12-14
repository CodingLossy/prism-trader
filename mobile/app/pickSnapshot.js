import { getDocumentAsync } from 'expo-document-picker';
import { File, Paths } from 'expo-file-system';
import { readPickedFile } from './bridge';

export async function pickSnapshot() {
  const result = await getDocumentAsync({ type: '*/*', multiple: false, copyToCacheDirectory: true });
  if (result.canceled) return null;
  const asset = result.assets[0];
  return readPickedFile(new File(asset.uri), Paths.cache.uri, asset.name);
}

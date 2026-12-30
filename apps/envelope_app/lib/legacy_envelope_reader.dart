import 'dart:math';
import 'dart:typed_data';

import 'android_secure_store.dart';

const androidLegacyEnvelopeLimit = 32 * 1024 * 1024;

// Providers can omit SIZE, report a stale size, or replace the file after
// selection. Probe one extra byte before handing a complete body to the codec.
Future<Uint8List> readLegacyEnvelope({
  required int? declaredSize,
  required Future<Uint8List> Function(int offset, int length) read,
  void Function(int loaded, int? total)? onProgress,
}) async {
  const tooBig = SecureStoreException('旧版单体信封超过 32 MiB，请用新版重新密封。');
  const changed = SecureStoreException('文件大小与选择时不符，请重新选择完整的离线信封。');
  if (declaredSize != null) {
    if (declaredSize > androidLegacyEnvelopeLimit) throw tooBig;
    if (declaredSize < 0) throw changed;
  }
  final bound = declaredSize ?? androidLegacyEnvelopeLimit;
  final builder = BytesBuilder(copy: false);
  while (true) {
    final length = min(1024 * 1024, bound - builder.length + 1);
    final bytes = await read(builder.length, length);
    if (builder.length + bytes.length > androidLegacyEnvelopeLimit) throw tooBig;
    if (bytes.length > length || builder.length + bytes.length > bound) {
      throw changed;
    }
    if (bytes.isEmpty) break;
    builder.add(bytes);
    onProgress?.call(builder.length, declaredSize);
    if (bytes.length < length) break;
  }
  if (declaredSize != null && builder.length != declaredSize) throw changed;
  return builder.takeBytes();
}

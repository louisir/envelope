import 'dart:convert';

/// A portable display name, also safe as one storage path component.
/// Leave room for collision suffixes on Android and Windows. The Android
/// storage bridge also truncates after 140 UTF-16 units.
String portableAttachmentName(String raw, {String fallbackExtension = ''}) {
  var name = raw
      .trim()
      .replaceAll(RegExp(r'[\x00-\x1f\\/:*?"<>|]'), '_')
      .replaceFirst(RegExp(r'[. ]+$'), '');
  if (name.isEmpty) name = 'file';
  final stem = name.split('.').first.trimRight();
  if (RegExp(
    r'^(CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|COM[0-9¹²³]|LPT[0-9¹²³])$',
    caseSensitive: false,
  ).hasMatch(stem)) {
    name = '_$name';
  }

  if (!name.contains('.') &&
      RegExp(r'^\.[a-zA-Z0-9]{1,16}$').hasMatch(fallbackExtension)) {
    name += fallbackExtension;
  }
  if (name.length <= 140 && utf8.encode(name).length <= 192) return name;

  final dot = name.lastIndexOf('.');
  final suffix = dot > 0 && name.length - dot <= 17 ? name.substring(dot) : '';
  final prefix = name.substring(0, name.length - suffix.length);
  final result = StringBuffer();
  var bytes = utf8.encode(suffix).length;
  for (final codePoint in prefix.runes) {
    final char = String.fromCharCode(codePoint);
    bytes += utf8.encode(char).length;
    if (bytes > 192 || result.length + char.length + suffix.length > 140) break;
    result.write(char);
  }
  final truncated = result.toString().replaceFirst(RegExp(r'[. ]+$'), '');
  return '${truncated.isEmpty ? 'file' : truncated}$suffix';
}

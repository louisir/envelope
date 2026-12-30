// Appended only to the D5 instrumentation copy of android_secure_store.dart.
class LabFiles {
  static late Directory root;
  static int _serial = 0;

  static File local(String uri) {
    final f = File.fromUri(Uri.parse(uri));
    if (f.parent.path != root.path || FileSystemEntity.isLinkSync(f.path)) {
      throw StateError('non-lab file');
    }
    return f;
  }

  static Uint8List read(String uri, int offset, int length) {
    final bytes = local(uri).readAsBytesSync();
    return bytes.sublist(offset, (offset + length).clamp(offset, bytes.length));
  }

  static AndroidSavedFile create(String name, String mime, [Uint8List? bytes]) {
    final f = File('${root.path}/${DateTime.now().microsecondsSinceEpoch}-${_serial++}.bin')
      ..createSync(exclusive: true);
    if (bytes != null) f.writeAsBytesSync(bytes, flush: true);
    return AndroidSavedFile(name:name, mime:mime, uri:f.uri.toString(),
        displayPath:f.path, bytes:f.lengthSync());
  }

  static AndroidSavedFile finish(AndroidSavedFile file, int bytes) {
    if (local(file.uri).lengthSync()!=bytes) throw StateError('incomplete file');
    return AndroidSavedFile(name:file.name, mime:file.mime, uri:file.uri,
        displayPath:file.displayPath, bytes:bytes);
  }

  static bool remove(String? uri) {
    if (uri==null || uri.isEmpty) return false;
    final f=local(uri);
    if (!f.existsSync()) return false;
    f.deleteSync();
    return true;
  }
}

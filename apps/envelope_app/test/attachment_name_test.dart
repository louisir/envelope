import 'dart:convert';
import 'package:envelope_app/attachment_name.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  test('portable names preserve labels without allowing a path', () {
    expect(portableAttachmentName(' 图片 说明.bin '), '图片 说明.bin');
    expect(portableAttachmentName('..'), 'file');
    expect(portableAttachmentName('报告', fallbackExtension: '.pdf'), '报告.pdf');
    expect(portableAttachmentName('..\\../a:b\u0000'), '.._.._a_b_');
    for (final reserved in ['nul', 'CON.txt', 'com¹', 'Lpt9.bin', 'AUX .txt']) {
      expect(portableAttachmentName(reserved), '_$reserved');
    }
    expect(portableAttachmentName('contact.bin'), 'contact.bin');
    expect(portableAttachmentName('CONTRACT.txt'), 'CONTRACT.txt');
  });

  test('long names fit the bridge and filesystem, preserving the extension', () {
    for (final unit in ['a', '字', '📬', 'a📬']) {
      final name = portableAttachmentName('${unit * 240}.bin');
      expect(utf8.encode(name).length, lessThanOrEqualTo(192));
      expect(name.length, lessThanOrEqualTo(140));
      expect(name, endsWith('.bin'));
      expect(utf8.decode(utf8.encode(name)), name);
      expect(portableAttachmentName(name), name);
    }
  });
}


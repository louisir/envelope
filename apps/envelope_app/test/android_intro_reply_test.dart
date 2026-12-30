import 'package:envelope_app/android_intro_reply.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  test('plain and empty introductions do not promise a response', () async {
    for (final session in [null, '', '  ']) {
      var sent = false;
      final status = await androidIntroReplyStatus(session, () async {
        sent = true;
      });
      expect(sent, isFalse);
      expect(status, isNull);
    }
  });

  test('only a confirmed submission reports success', () async {
    var attempts = 0;
    final status = await androidIntroReplyStatus('session-test', () async {
      attempts++;
    });
    expect(attempts, 1);
    expect(status, contains('已发送互加请求'));
  });

  test('a lost response preserves the contact and gives a fallback', () async {
    final status = await androidIntroReplyStatus('session-test', () async {
      throw StateError('private transport detail');
    });
    expect(status, contains('联系人已保存'));
    expect(status, contains('分享你的联系人'));
    expect(status, isNot(contains('已发送')));
    expect(status, isNot(contains('private transport detail')));
  });
}

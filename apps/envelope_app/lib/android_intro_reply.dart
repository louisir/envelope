/// The contact has already been saved. A reply is a separate network action.
Future<String?> androidIntroReplyStatus(
  String? sessionId,
  Future<void> Function() send,
) async {
  if (sessionId == null || sessionId.trim().isEmpty) return null;
  try {
    await send();
    return '已发送互加请求，等待对方确认。';
  } catch (_) {
    return '联系人已保存，但未能确认互加请求是否送达。请让对方检查请求，或向对方分享你的联系人。';
  }
}

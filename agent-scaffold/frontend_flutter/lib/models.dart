import 'package:shared_preferences/shared_preferences.dart';

/// 后端服务地址（Flutter 是独立原生进程，需要完整 URL，不能用相对路径）。
/// 默认填电脑局域网 IP（手机需与电脑在同一 WiFi 才能连通）。可在 App 内“设置”里修改。
String backendBaseUrl = 'http://192.168.124.49:8000';

const String _kBackendUrlKey = 'backend_base_url';

/// 启动时从本地存储读取后端地址；首次运行使用默认值。
Future<void> loadBackendUrl() async {
  try {
    final prefs = await SharedPreferences.getInstance();
    final saved = prefs.getString(_kBackendUrlKey);
    if (saved != null && saved.isNotEmpty) {
      backendBaseUrl = saved;
    }
  } catch (_) {
    // 存储不可用时保持默认值
  }
}

/// 保存后端地址到本地存储，供下次启动使用。
Future<void> saveBackendUrl(String url) async {
  final trimmed = url.trim();
  if (trimmed.isEmpty) return;
  backendBaseUrl = trimmed;
  try {
    final prefs = await SharedPreferences.getInstance();
    await prefs.setString(_kBackendUrlKey, trimmed);
  } catch (_) {}
}

enum Role { user, assistant }

/// 一条消息里的内容块：要么是文本（流式追加），要么是一次工具调用。
abstract class ContentBlock {
  const ContentBlock();
}

class TextBlock extends ContentBlock {
  final StringBuffer _buf = StringBuffer();
  String get text => _buf.toString();
  void append(String s) => _buf.write(s);
}

class ToolBlock extends ContentBlock {
  final String name;
  final String args;
  String result;
  final List<String> imageUrls = [];

  ToolBlock({required this.name, required this.args, this.result = ''});
}

class Message {
  final Role role;
  final List<ContentBlock> blocks = [];

  Message(this.role);

  /// 追加一段流式 token：确保最后一块是文本块。
  void appendToken(String text) {
    if (blocks.isEmpty || blocks.last is! TextBlock) {
      blocks.add(TextBlock());
    }
    (blocks.last as TextBlock).append(text);
  }

  factory Message.user(String text) {
    final m = Message(Role.user);
    final tb = TextBlock();
    tb.append(text);
    m.blocks.add(tb);
    return m;
  }
}

/// 从工具结果文本里提取截图图片的完整 URL。
/// 后端返回的相对路径 /screenshots/xxx.png 需要拼上后端 base。
List<String> extractScreenshotUrls(String text) {
  final urls = <String>{};

  // 1) Markdown 图片链接：![alt](url)
  final md = RegExp(r'!\[[^\]]*\]\(([^)]+)\)');
  for (final m in md.allMatches(text)) {
    final url = m.group(1)!;
    if (url.contains('/screenshots/')) {
      urls.add(url.startsWith('/') ? '$backendBaseUrl$url' : url);
    }
  }

  // 2) 文本里的裸绝对地址（如"查看原图"链接）
  final bare = RegExp(r'https?://[^\s)]*screenshots/[^\s)]+');
  for (final m in bare.allMatches(text)) {
    urls.add(m.group(0)!);
  }

  return urls.toList();
}

/// 去掉 Markdown 图片链接，得到干净的文本。
String cleanResultText(String text) {
  return text.replaceAll(RegExp(r'!\[[^\]]*\]\([^)]*\)'), '').trim();
}

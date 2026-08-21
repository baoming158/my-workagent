import 'dart:async';
import 'dart:convert';

import 'package:http/http.dart' as http;

import 'models.dart';

typedef EventHandler = void Function(Map<String, dynamic> event);

/// 对接后端 /chat 的 SSE 客户端。
///
/// 后端每个事件格式为：`data: {json}\n\n`
/// 事件类型：token / tool_call / tool_result / done
class SseService {
  final http.Client _client = http.Client();

  SseService();

  Future<void> streamChat(
    String message, {
    required EventHandler onEvent,
    required void Function(Object error) onError,
  }) async {
    final url = Uri.parse('$backendBaseUrl/chat');
    final request = http.Request('POST', url)
      ..headers['Content-Type'] = 'application/json'
      ..body = jsonEncode({'message': message});

    http.StreamedResponse response;
    try {
      response = await _client.send(request);
    } catch (e) {
      onError(e);
      return;
    }

    if (response.statusCode != 200) {
      onError('后端返回状态码 ${response.statusCode}（请确认后端已在 8000 端口启动）');
      return;
    }

    String dataBuffer = '';
    String lineBuffer = '';
    try {
      await for (final chunk in response.stream.transform(utf8.decoder)) {
        lineBuffer += chunk;
        final lines = lineBuffer.split('\n');
        lineBuffer = lines.removeLast(); // 保留可能未结束的一行
        for (final raw in lines) {
          final line = raw.trim();
          if (line.isEmpty) {
            // 空行 = 一个事件结束
            if (dataBuffer.isNotEmpty) {
              _dispatch(dataBuffer, onEvent);
              dataBuffer = '';
            }
            continue;
          }
          if (line.startsWith('data:')) {
            dataBuffer += line.substring(5).trim();
          }
          // 忽略 event:/id:/注释 等其它字段
        }
      }
      if (dataBuffer.isNotEmpty) {
        _dispatch(dataBuffer, onEvent);
      }
    } catch (e) {
      onError(e);
    }
  }

  void _dispatch(String data, EventHandler onEvent) {
    try {
      final event = jsonDecode(data);
      if (event is Map<String, dynamic>) {
        onEvent(event);
      }
    } catch (_) {
      // 忽略心跳 / 非 JSON 行
    }
  }

  void dispose() => _client.close();
}

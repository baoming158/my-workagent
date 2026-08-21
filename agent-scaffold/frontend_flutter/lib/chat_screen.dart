import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:url_launcher/url_launcher.dart';

import 'models.dart';
import 'sse_service.dart';

class ChatScreen extends StatefulWidget {
  const ChatScreen({super.key});

  @override
  State<ChatScreen> createState() => _ChatScreenState();
}

class _ChatScreenState extends State<ChatScreen> {
  final List<Message> _messages = [];
  final TextEditingController _controller = TextEditingController();
  final ScrollController _scrollController = ScrollController();
  final SseService _sse = SseService();
  Message? _active;
  bool _busy = false;

  @override
  void dispose() {
    _controller.dispose();
    _scrollController.dispose();
    _sse.dispose();
    super.dispose();
  }

  void _scrollToBottom() {
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (_scrollController.hasClients) {
        _scrollController.animateTo(
          _scrollController.position.maxScrollExtent,
          duration: const Duration(milliseconds: 200),
          curve: Curves.easeOut,
        );
      }
    });
  }

  Future<void> _send() async {
    final text = _controller.text.trim();
    if (text.isEmpty || _busy) return;
    _controller.clear();
    setState(() {
      _messages.add(Message.user(text));
      _active = Message(Role.assistant);
      _messages.add(_active!);
      _busy = true;
    });
    _scrollToBottom();

    try {
      await _sse.streamChat(
        text,
        onEvent: (event) {
          final type = event['type'];
          setState(() {
            if (type == 'token') {
              _active!.appendToken(event['text'] ?? '');
            } else if (type == 'tool_call') {
              _active!.blocks.add(ToolBlock(
                name: event['name'] ?? '',
                args: event['args'] ?? '{}',
              ));
            } else if (type == 'tool_result') {
              _attachResult(event['name'] ?? '', event['result'] ?? '');
            } else if (type == 'done') {
              _active = null;
            }
          });
          _scrollToBottom();
        },
        onError: (e) {
          setState(() {
            _active!.appendToken('\n\n[连接错误] $e');
            _active = null;
          });
        },
      );
    } finally {
      setState(() {
        _busy = false;
        _active = null;
      });
    }
  }

  void _attachResult(String name, String result) {
    // 挂到最后一个同名且还未填结果的工具块
    for (int i = _active!.blocks.length - 1; i >= 0; i--) {
      final b = _active!.blocks[i];
      if (b is ToolBlock && b.name == name && b.result.isEmpty) {
        b.result = result;
        b.imageUrls.addAll(extractScreenshotUrls(result));
        return;
      }
    }
    final tb = ToolBlock(name: name, args: '{}', result: result);
    tb.imageUrls.addAll(extractScreenshotUrls(result));
    _active!.blocks.add(tb);
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      appBar: AppBar(
        title: const Text('Mini Agent Workbench · Flutter'),
        actions: [
          IconButton(
            icon: const Icon(Icons.settings),
            tooltip: '设置后端地址',
            onPressed: _showSettings,
          ),
        ],
      ),
      body: Column(
        children: [
          Expanded(
            child: ListView.builder(
              controller: _scrollController,
              padding: const EdgeInsets.all(12),
              itemCount: _messages.length,
              itemBuilder: (context, index) => _buildMessage(_messages[index]),
            ),
          ),
          _buildInputBar(),
        ],
      ),
    );
  }

  Widget _buildInputBar() {
    return SafeArea(
      child: Padding(
        padding: const EdgeInsets.fromLTRB(12, 8, 12, 12),
        child: Row(
          children: [
            Expanded(
              child: TextField(
                controller: _controller,
                decoration: const InputDecoration(
                  hintText: '试着说：打开钉钉并截图 / 现在几点了',
                  border: OutlineInputBorder(),
                  contentPadding: EdgeInsets.symmetric(horizontal: 12, vertical: 8),
                ),
                onSubmitted: (_) => _send(),
              ),
            ),
            const SizedBox(width: 8),
            IconButton.filled(
              onPressed: _busy ? null : _send,
              icon: _busy
                  ? const SizedBox(
                      width: 18,
                      height: 18,
                      child: CircularProgressIndicator(strokeWidth: 2),
                    )
                  : const Icon(Icons.send),
            ),
          ],
        ),
      ),
    );
  }

  Widget _buildMessage(Message m) {
    final isUser = m.role == Role.user;
    return Align(
      alignment: isUser ? Alignment.centerRight : Alignment.centerLeft,
      child: Container(
        margin: const EdgeInsets.symmetric(vertical: 6),
        padding: const EdgeInsets.all(12),
        constraints: BoxConstraints(
          maxWidth: MediaQuery.of(context).size.width * 0.85,
        ),
        decoration: BoxDecoration(
          color: isUser ? Colors.indigo : Colors.grey.shade200,
          borderRadius: BorderRadius.circular(12),
        ),
        child: isUser ? _buildUserContent(m) : _buildAssistantContent(m),
      ),
    );
  }

  Widget _buildUserContent(Message m) {
    final tb = m.blocks.whereType<TextBlock>().first;
    return Text(tb.text, style: const TextStyle(color: Colors.white));
  }

  Widget _buildAssistantContent(Message m) {
    final children = <Widget>[];
    for (final block in m.blocks) {
      if (block is TextBlock) {
        if (block.text.trim().isNotEmpty) {
          children.add(SelectableText(block.text));
        }
      } else if (block is ToolBlock) {
        children.add(_buildToolBlock(block));
      }
    }
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: children,
    );
  }

  Widget _buildToolBlock(ToolBlock b) {
    String prettyArgs = b.args;
    try {
      final decoded = jsonDecode(b.args);
      prettyArgs = const JsonEncoder.withIndent('  ').convert(decoded);
    } catch (_) {}

    final cleaned = cleanResultText(b.result);
    final hasResult = cleaned.isNotEmpty;

    return Container(
      margin: const EdgeInsets.only(top: 8),
      padding: const EdgeInsets.all(10),
      decoration: BoxDecoration(
        color: Colors.black.withValues(alpha: 0.06),
        borderRadius: BorderRadius.circular(8),
        border: Border.all(color: Colors.grey.shade400),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text('🔧 调用工具：${b.name}',
              style: const TextStyle(fontWeight: FontWeight.bold)),
          const SizedBox(height: 4),
          Text('参数：$prettyArgs',
              style: const TextStyle(fontFamily: 'monospace', fontSize: 12)),
          if (hasResult) ...[
            const SizedBox(height: 6),
            const Text('→ 返回：', style: TextStyle(fontWeight: FontWeight.w600)),
            SelectableText(cleaned,
                style: const TextStyle(fontFamily: 'monospace', fontSize: 12)),
          ],
          if (b.imageUrls.isNotEmpty) ...[
            const SizedBox(height: 8),
            Wrap(
              spacing: 8,
              runSpacing: 8,
              children: b.imageUrls
                  .map((url) => GestureDetector(
                        onTap: () => _openImage(url),
                        child: ConstrainedBox(
                          constraints:
                              const BoxConstraints(maxWidth: 280, maxHeight: 360),
                          child: Image.network(url, fit: BoxFit.contain),
                        ),
                      ))
                  .toList(),
            ),
          ],
        ],
      ),
    );
  }

  Future<void> _showSettings() async {
    final ctrl = TextEditingController(text: backendBaseUrl);
    final result = await showDialog<String>(
      context: context,
      builder: (ctx) => AlertDialog(
        title: const Text('后端服务地址'),
        content: TextField(
          controller: ctrl,
          decoration: const InputDecoration(
            hintText: 'http://电脑IP:8000',
            border: OutlineInputBorder(),
          ),
          autofocus: true,
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(ctx),
            child: const Text('取消'),
          ),
          TextButton(
            onPressed: () => Navigator.pop(ctx, ctrl.text.trim()),
            child: const Text('保存'),
          ),
        ],
      ),
    );
    if (result != null && result.isNotEmpty) {
      await saveBackendUrl(result);
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(content: Text('后端地址已设为：$result')),
        );
      }
    }
  }

  Future<void> _openImage(String url) async {
    final uri = Uri.parse(url);
    if (await canLaunchUrl(uri)) {
      await launchUrl(uri, mode: LaunchMode.externalApplication);
    }
  }
}

// 示例技能 handler（CommonJS）。放入 skills/<name>/handler.js 即被动态注册。
// 对标 WorkBuddy：~/.workbuddy/skills/ 下放 SKILL.md + handler，重启即加载。
exports.parameters = {
  type: 'object',
  properties: { name: { type: 'string', description: '要问候的名字' } },
  required: [],
};

exports.run = async (args) => {
  const who = args?.name || '朋友';
  return `👋 你好，${who}！这是一个通过 skills/ 目录动态加载的技能示例。`;
};

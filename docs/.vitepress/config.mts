import { defineConfig } from 'vitepress'

export default defineConfig({
  lang: 'zh-CN',
  title: 'ZenAgent',
  description: '可读、可嵌入、可修改的编码 Agent 运行时',
  base: '/zen-agent/',
  // Only product docs become pages; everything else stays GitHub-only.
  srcExclude: [
    'README.md',
    'explorer/**',
    'superpowers/**',
    'research/**',
    'reviews/**',
    'arch-gov/**',
    'demo/**',
    'posts/**',
    'za/**',
  ],
  head: [['link', { rel: 'icon', href: '/zen-agent/logo.png' }]],
  themeConfig: {
    logo: '/logo.png',
    nav: [
      { text: '指南', link: '/guide/quick-start' },
      { text: '内核', link: '/internals/agent-loop' },
      { text: '参考', link: '/reference/contracts' },
      { text: '项目', link: '/feature-map' },
    ],
    sidebar: [
      {
        text: '开始',
        items: [
          { text: '快速开始', link: '/guide/quick-start' },
          { text: '架构总览', link: '/architecture' },
        ],
      },
      {
        text: '使用指南',
        items: [
          { text: 'CLI', link: '/guide/cli' },
          { text: 'TUI', link: '/guide/tui' },
          { text: '斜杠命令', link: '/guide/commands' },
          { text: '项目与全局作用域', link: '/guide/projects' },
          { text: '配置与目录', link: '/guide/config' },
          { text: '工具与权限', link: '/guide/tools-permissions' },
          { text: 'MCP', link: '/guide/mcp' },
          { text: '插件与连接器', link: '/guide/plugins' },
          { text: 'Skills 与模板', link: '/guide/skills-templates' },
          { text: '扩展', link: '/guide/extensions' },
          { text: '会话 / 导出 / 用量', link: '/guide/sessions' },
          { text: 'RPC 与 Python SDK', link: '/guide/rpc-sdk' },
          { text: 'ACP 与编辑器', link: '/guide/acp' },
          { text: '构建下游产品（App SDK 与桌面壳）', link: '/guide/downstream-apps' },
          { text: '自动化任务', link: '/guide/automations' },
          { text: 'Bot（zen bot）', link: '/guide/bot' },
          { text: '界面语言（i18n）', link: '/guide/i18n' },
        ],
      },
      {
        text: '内核导读',
        items: [
          { text: '类型与事件', link: '/internals/types-events' },
          { text: 'Provider 层', link: '/internals/providers' },
          { text: 'Agent Loop', link: '/internals/agent-loop' },
          { text: 'Agent 类', link: '/internals/agent-class' },
          { text: '工具内核', link: '/internals/tools-internals' },
          { text: 'Web 搜索链', link: '/internals/web-search' },
          { text: '上下文与压缩', link: '/internals/context-compaction' },
          { text: '护栏与校验', link: '/internals/guardrails' },
          { text: '持久化 / 重试 / 崩溃', link: '/internals/persistence' },
          { text: 'Run 账本', link: '/internals/run-ledger' },
          { text: 'MCP 内核', link: '/internals/mcp-internals' },
          { text: '扩展内核', link: '/internals/extensions-internals' },
          { text: '累计三层 Harness：Coding → Bot → Swarm', link: '/internals/three-layer-harness' },
        ],
      },
      {
        text: '速查',
        items: [
          { text: '核心契约', link: '/reference/contracts' },
          { text: '事件全表', link: '/reference/events' },
          { text: '文件地图', link: '/reference/file-map' },
        ],
      },
      {
        text: '项目',
        items: [
          { text: '功能地图', link: '/feature-map' },
          { text: '四端能力矩阵', link: '/frontend-matrix' },
          { text: '功能清单', link: '/feature-inventory' },
          { text: '测试策略', link: '/testing' },
          { text: '开发与发版', link: '/development' },
          { text: '评测全景', link: '/eval-landscape' },
        ],
      },
    ],
    socialLinks: [
      { icon: 'github', link: 'https://github.com/encyc/zen-agent' },
    ],
    footer: {
      message: '基于 MIT License 开源',
      copyright: 'Copyright © 2026-present Justin Gao',
    },
    editLink: {
      pattern: 'https://github.com/encyc/zen-agent/edit/main/docs/:path',
      text: '在 GitHub 上编辑此页',
    },
    lastUpdated: {
      text: '最后更新',
      formatOptions: { dateStyle: 'medium' },
    },
    search: {
      provider: 'local',
    },
    outline: {
      level: [2, 3],
      label: '本页目录',
    },
    docFooter: {
      prev: '上一页',
      next: '下一页',
    },
  },
})

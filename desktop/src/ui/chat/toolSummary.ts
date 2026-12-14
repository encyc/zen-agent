export interface ToolSummaryInput {
  name: string
  args: Record<string, unknown>
  argsPreview: string
}

export function summaryFor(node: ToolSummaryInput): string {
  const args = node.args
  const get = (key: string): string => {
    const value = args[key]
    return typeof value === 'string' ? value : ''
  }
  switch (node.name) {
    case 'bash':
    case 'wait':
      return get('command') || node.argsPreview
    case 'read_file':
    case 'read_image':
    case 'write_file':
    case 'edit_file':
    case 'list_dir':
      return get('path') || node.argsPreview
    case 'render_chart':
      return get('title') || node.argsPreview
    case 'glob':
      return get('pattern') || node.argsPreview
    case 'grep':
      return get('pattern') || node.argsPreview
    case 'web_search':
      return get('query') || node.argsPreview
    case 'fetch':
      return get('url') || node.argsPreview
    case 'subagent':
      return get('name') || get('description') || node.argsPreview
    case 'subagent_control':
      return [get('action'), get('id')].filter(Boolean).join(' · ') || node.argsPreview
    case 'todo':
      return String(args.op ?? '') || node.argsPreview
    default:
      return node.argsPreview
  }
}

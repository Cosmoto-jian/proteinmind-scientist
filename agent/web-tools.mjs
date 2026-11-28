import { execFile } from 'node:child_process';
import { promisify } from 'node:util';

const run = promisify(execFile);
const host = {
  services: ['/usr/bin/systemctl', 'list-units', '--type=service', '--state=running', '--no-pager', '--no-legend', '--plain'],
  uptime: ['/usr/bin/uptime'],
  memory: ['/usr/bin/free', '-h'],
  disk: ['/usr/bin/df', '-h', '/'],
};

export default function register(pi) {
  function tool(name, description, actions, command) {
    pi.registerTool({
      name, label: name, description,
      parameters: { type: 'object', properties: { action: { type: 'string', enum: actions } }, required: ['action'], additionalProperties: false },
      async execute(_id, {action}, signal) {
        if (!actions.includes(action)) throw new Error('Unknown action');
        const [file, ...args] = command(action);
        const {stdout} = await run(file, args, {signal, timeout: 90000, maxBuffer: 65536});
        return {content: [{type: 'text', text: stdout.trim()}], details: {action}};
      },
    });
  }
  tool('host_status', 'Read the current Huawei server status. For running services use services.', Object.keys(host), action => host[action]);
  tool('ppb_api', 'Check ppb health or submit/check the approved E. coli adenylate kinase conformation comparison (4AKE and 1AKE, chain A). Returns real ppb job and structural summary.', ['health', 'submit', 'status', 'result'], action => ['/usr/local/bin/ppb-api', action]);
}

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
  tool('ppb_api', 'Check PPB health or read the conversation’s archived PPB result.', ['health', 'status', 'result'], action => ['/usr/local/bin/ppb-api', action]);
  tool('public_structure', 'Show a public 3D structure in Results. Select its exact PDB accession: 6B3R (mouse Piezo1), 4AKE, or 1AKE.', ['6B3R', '4AKE', '1AKE'],
    action => ['/opt/pi-bridge/venv/bin/python', '-I', '/opt/pi-bridge/public_structure.py', action]);
  tool('science_skill', 'Read the instructions for a supported ProteinMind science workflow.', ['public-pdb-structure', 'adenylate-kinase-msa'],
    action => ['/bin/cat', `/etc/pi-bridge/skills/${action}/SKILL.md`]);
}

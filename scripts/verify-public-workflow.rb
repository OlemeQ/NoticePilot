# frozen_string_literal: true

require 'psych'

class WorkflowPolicyError < StandardError; end

REVIEWED_WORKFLOWS = %w[ci.yml].freeze
ALLOWED_EVENTS = %w[pull_request push workflow_dispatch].freeze
ALLOWED_RUNNERS = %w[ubuntu-24.04].freeze
ALLOWED_ACTIONS = %w[actions/checkout actions/setup-node actions/setup-python].freeze
ENV_KEYS = %w[
  CI PYTHONDONTWRITEBYTECODE NOTICEPILOT_ENABLE_REFERENCE_FEED NOTICEPILOT_ENABLE_SLITE_FEED
  NOTICEPILOT_ENABLE_ACADEMIC_RUNTIME NOTICEPILOT_ENABLE_ACADEMIC_DIRECT_FEED
  NOTICEPILOT_ENABLE_ACADEMIC_DIRECT_FEED_PROVISIONING NOTICEPILOT_PUBLIC_ACADEMIC_BETA
  NOTICEPILOT_ENABLE_PUBLISHED_NOTICE_SUBSCRIPTION
].freeze
QUALITY_COMMAND = 'npm run ci:javascript'
COMMANDS = [
  'npm ci --ignore-scripts --no-audit --no-fund',
  'python -m pip --isolated install --disable-pip-version-check -r packages/noticepilot-knu-crawler/requirements.txt',
  QUALITY_COMMAND
].freeze

def require_policy(condition, message)
  raise WorkflowPolicyError, message unless condition
end

# Psych's object loader uses YAML 1.1 scalar resolution, which can turn the
# GitHub Actions key "on" into true. Read the syntax tree without construction.
def yaml_value(node, depth = 0)
  require_policy(depth <= 32, 'YAML nesting limit exceeded')
  require_policy(!node.respond_to?(:anchor) || node.anchor.nil?, 'YAML aliases and anchors are not supported')
  require_policy(!node.respond_to?(:tag) || node.tag.nil?, 'explicit YAML tags are not supported')

  case node
  when Psych::Nodes::Mapping
    node.children.each_slice(2).with_object({}) do |(key, value), mapping|
      require_policy(key.is_a?(Psych::Nodes::Scalar) && key.value != '<<', 'invalid or merged YAML key')
      name = yaml_value(key, depth + 1)
      require_policy(name.is_a?(String), 'YAML mapping keys must be strings')
      require_policy(!mapping.key?(name), 'duplicate YAML key')
      mapping[name] = yaml_value(value, depth + 1)
    end
  when Psych::Nodes::Sequence
    node.children.map { |child| yaml_value(child, depth + 1) }
  when Psych::Nodes::Scalar
    return false if node.plain && node.value == 'false'
    return true if node.plain && node.value == 'true'
    return nil if node.plain && (node.value.empty? || %w[~ null Null NULL].include?(node.value))

    node.value
  else
    raise WorkflowPolicyError, 'unsupported YAML node or alias'
  end
end

def mapping_fields(value, allowed, label)
  require_policy(value.is_a?(Hash), "#{label} must be a mapping")
  require_policy(!value.key?('continue-on-error'), 'continue-on-error weakens the public gate')
  require_policy((value.keys - allowed).empty?, "#{label} contains an unreviewed field")
end

def check_permissions(value)
  allowed = value.is_a?(Hash) && value.all? do |scope, level|
    scope == 'contents' ? %w[read none].include?(level) : %w[actions id-token pull-requests].include?(scope) && level == 'none'
  end
  require_policy(allowed, 'permissions must explicitly grant at most contents: read, with OIDC disabled')
end

def check_environment(environment)
  require_policy(environment.is_a?(Hash) && environment.all? do |key, value|
    ENV_KEYS.include?(key) && [true, false, 'true', 'false', '1'].include?(value)
  end, 'env must use reviewed literal values and may not reference secrets or expressions')
end

def check_action(step, permissions)
  match = /\A(actions\/[a-z-]+)@[a-f0-9]{40}\z/.match(step['uses'].to_s)
  require_policy(match && ALLOWED_ACTIONS.include?(match[1]), 'action must be reviewed and pinned to a full commit SHA')
  case match[1]
  when 'actions/checkout'
    inputs = step['with']
    mapping_fields(inputs, %w[persist-credentials fetch-depth], 'checkout inputs')
    require_policy(inputs['persist-credentials'] == false, 'checkout requires persist-credentials: false')
    require_policy(permissions['contents'] == 'read', 'checkout requires effective contents: read permission')
  when 'actions/setup-node'
    inputs = step['with']
    mapping_fields(inputs, %w[node-version package-manager-cache], 'setup-node inputs')
    require_policy(inputs['package-manager-cache'] == false, 'setup-node cache must be disabled')
  when 'actions/setup-python'
    mapping_fields(step['with'], %w[python-version], 'setup-python inputs')
  end
  match[1]
end

def check_steps(steps, permissions)
  require_policy(steps.is_a?(Array) && !steps.empty?, 'job must contain steps')
  actions = []
  quality_steps = 0
  steps.each do |step|
    mapping_fields(step, %w[name uses with run env], 'step')
    check_environment(step['env']) if step.key?('env')
    require_policy(step.key?('run') ^ step.key?('uses'), 'step must specify exactly one action or shell command')
    if step.key?('uses')
      actions << check_action(step, permissions)
    else
      require_policy(!step.key?('with') && COMMANDS.include?(step['run']), 'unapproved shell command')
      quality_steps += 1 if step['run'] == QUALITY_COMMAND
    end
  end
  [actions, quality_steps]
end

def check_jobs(jobs, workflow_permissions)
  require_policy(jobs.is_a?(Hash) && !jobs.empty?, 'workflow must define jobs')
  jobs.each_with_object({}) do |(id, job), checked|
    require_policy(job.is_a?(Hash) && !job.key?('uses'), 'reusable workflow jobs require separate review')
    mapping_fields(job, %w[name runs-on timeout-minutes env permissions steps], 'job')
    require_policy(ALLOWED_RUNNERS.include?(job['runs-on']), 'runner must use a reviewed GitHub-hosted label')
    permissions = job.fetch('permissions', workflow_permissions)
    check_permissions(permissions)
    check_environment(job['env']) if job.key?('env')
    checked[id] = check_steps(job['steps'], permissions)
  end
end

def check_workflow(path)
  require_policy(File.file?(path) && !File.symlink?(path), 'expected a regular workflow file')
  require_policy(File.size(path) <= 512 * 1024, 'workflow exceeds the YAML size limit')
  stream = Psych.parse_stream(File.read(path, encoding: 'UTF-8'))
  require_policy(stream.children.length == 1 && stream.children.first.root, 'expected exactly one YAML document')
  workflow = yaml_value(stream.children.first.root)
  mapping_fields(workflow, %w[name on permissions env jobs], 'workflow')
  events = workflow['on']
  names = events.is_a?(Hash) ? events.keys : Array(events)
  require_policy(!names.empty? && (names - ALLOWED_EVENTS).empty?, 'workflow contains an unreviewed event')
  if events.is_a?(Hash)
    pull_request_options = events['pull_request']
    require_policy(pull_request_options.nil? || pull_request_options == {},
                   'pull_request event options must be empty')
  end
  check_permissions(workflow['permissions'])
  check_environment(workflow['env']) if workflow.key?('env')
  jobs = check_jobs(workflow['jobs'], workflow['permissions'])
  return unless File.basename(path) == 'ci.yml'

  require_policy(names.include?('pull_request'), 'public CI must run on the pull_request event')
  actions, quality_steps = jobs.fetch('public-ci', [[], 0])
  require_policy(actions.sort == ALLOWED_ACTIONS.sort && quality_steps == 1, 'public-ci must run the reviewed actions and quality command')
end

directory = ARGV.fetch(0)
files = Dir.children(directory).grep(/\.ya?ml\z/i).sort
files.each do |file|
  begin
    check_workflow(File.join(directory, file))
  rescue Psych::SyntaxError, WorkflowPolicyError, SystemCallError => e
    reason = e.is_a?(Psych::SyntaxError) ? 'invalid YAML syntax' : e.message
    abort "#{file}: #{reason}"
  end
end
abort 'reviewed workflow inventory differs' unless files == REVIEWED_WORKFLOWS

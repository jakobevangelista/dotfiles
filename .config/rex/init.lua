local terminal = 'com.superlogical.terminal'
local opening_projects = {}

rex.bind('ctrl+a>ctrl+a', 'pane.send_key', { key = 'ctrl+a' })
rex.bind('shift+enter', terminal .. '.write', { data = '\27[13;2u' })

local directions = { h = 'left', j = 'down', k = 'up', l = 'right' }
for key, direction in pairs(directions) do
  rex.bind('ctrl+' .. key, function()
    local process = rex.block.call(terminal, 'process', {})
    local foreground = process and process.foreground and process.foreground.name
    if not foreground or foreground == 'fzf' or foreground == 'nvim' or foreground == 'vim' or foreground == 'vi' then
      return false
    end
    return rex.session.focus_direction { direction = direction } ~= nil
  end)
end

local function project_paths()
  local result = assert(rex.exec({ '/bin/sh', '-c', [[
    for path in "$HOME"/* "$HOME"/personal/* "$HOME"/inngest-work/*; do
      case "$path" in
        "$HOME"/support) [ -d "$path" ] || continue ;;
        *) [ -e "$path/.git" ] || [ -e "$path/.jj" ] || continue ;;
      esac
      (cd -P -- "$path" && printf '%s\0' "$PWD")
    done
  ]] }, { timeout = 5 }))
  assert(result.ok, result.stderr)
  return result.stdout:gmatch('([^%z]+)%z')
end

local function select_session(client_id, session_id)
  local client = assert(rex.call('client.inspect', { client_id = client_id }))
  for _, action in ipairs(client.actions or {}) do
    if action.name == 'session.select' then
      local fields = action.args and action.args.properties or {}
      local argument = fields.session_id and 'session_id' or fields.session and 'session' or 'id'
      rex.client.queue(action.name, { [argument] = session_id })
      return
    end
  end
  rex.client.queue('session.select', { id = session_id })
end

rex.action {
  name = 'open_project',
  title = 'Open Project…',
  run = function(ctx)
    -- The Mac can resolve this shortcut locally while an Odin pane is focused.
    if ctx.server then
      return assert(rex.server(ctx.server).call('client.action', {
        action = 'open_project',
        origin = ctx.origin,
        session_id = ctx.session_id,
        block_id = ctx.block_id,
      }))
    end

    local items, sessions, projects = {}, {}, {}
    local home_prefix = os.getenv('HOME') .. '/'

    for _, session in ipairs(assert(rex.call('session.list')).sessions) do
      sessions[session.label] = true
      table.insert(items, { id = session.session_id, title = session.label, icon = 'terminal', detail = 'Open' })
    end

    for path in project_paths() do
      local label = path:sub(1, #home_prefix) == home_prefix and path:sub(#home_prefix + 1) or path
      if #label <= 128 and not label:find('%c') and not sessions[label] and not projects[path] then
        projects[path] = label
        table.insert(items, { id = path, title = label, icon = 'folder' })
      end
    end

    local selection = rex.ui.pick { title = 'Open Project', placeholder = 'Find a project or session', items = items }
    if not selection then
      return
    end

    local label = projects[selection]
    if label then
      for _, session in ipairs(assert(rex.call('session.list')).sessions) do
        if session.label == label then
          select_session(ctx.client_id, session.session_id)
          return
        end
      end
      if opening_projects[label] then
        return
      end
      opening_projects[label] = true
      local created, err = rex.call('session.create', {
        label = label,
        initial_windows = {
          { window_label = 'shell', layout = rex.layout.block { flavor = terminal .. '.shell', options = { cwd = selection } } },
        },
      })
      opening_projects[label] = nil
      assert(created, err)
      selection = created.session_id
    end

    select_session(ctx.client_id, selection)
  end,
}

rex.bind('ctrl+a>ctrl+f', 'open_project')

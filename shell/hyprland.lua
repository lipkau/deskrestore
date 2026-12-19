-- Loaded at the end of the user's Hyprland config, after Omarchy has put its own folder first on PATH.
-- With this folder in front of it, Omarchy's menu and its update prompt find the shim.
local shim = os.getenv("HOME") .. "/.local/lib/omarchy-reopen-windows/shell/shim"
local folders = { shim }
for folder in (os.getenv("PATH") or "/usr/local/bin:/usr/bin"):gmatch("[^:]+") do
  if folder ~= shim then
    table.insert(folders, folder)
  end
end
hl.env("PATH", table.concat(folders, ":"))

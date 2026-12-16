{%- assign exp = row.experiment -%}
{%- assign baseline = row.baseline -%}
{%- if baseline == nil -%}
  {%- unless exp.is_experiment or exp.custom_instructions or exp.skills_enabled or exp.custom_agent or exp.al_lsp_enabled or exp.mcp_servers.size > 0 or exp.plugins.size > 0 -%}
    {%- assign baseline = true -%}
  {%- endunless -%}
{%- endif -%}
{%- if baseline -%}
  Baseline
{%- elsif exp.custom_instructions and row.benchmark_version == "0.6.1" or row.benchmark_version == "0.7.1" -%}
  Inline knowledge
{%- else -%}
  Experiment
  {%- if exp.custom_instructions %} · Custom instructions{% endif -%}
  {%- if exp.skills_enabled %} · Skills{% endif -%}
  {%- if exp.custom_agent %} · Custom agent{% endif -%}
  {%- if exp.al_lsp_enabled %} · AL LSP{% endif -%}
  {%- if exp.mcp_servers.size > 0 %} · MCP{% endif -%}
  {%- for plugin in exp.plugins -%}
    {%- assign parts = plugin | split: "@" -%}
    {%- if parts.first == "BCQuality" %} · BCQuality {{ parts[1] | slice: 0, 8 | default: "(revision unknown)" | escape }}{% else %} · Other plugin{% endif -%}
  {%- endfor -%}
{%- endif -%}

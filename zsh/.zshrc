
# [[ -o interactive ]] || exit 0

# TRAMP (Emacs over ssh) logs in with TERM=dumb and waits for a plain prompt: Powerlevel10k's prompt, or anything else
# below, makes it hang. .zshenv sees TERM=dumb first (it also serves Emacs' M-x shell), sets a plain prompt and
# changes TERM, so the test here is its marker.
if [[ -n $_zsh_dumb_term ]]; then
  PS1='$ '
  return
fi

# Enable Powerlevel10k instant prompt. Should stay close to the top of ~/.zshrc.
# Initialization code that may require console input (password prompts, [y/n]
# confirmations, etc.) must go above this block; everything else may go below.
if [[ -r "${XDG_CACHE_HOME:-$HOME/.cache}/p10k-instant-prompt-${(%):-%n}.zsh" ]]; then
  source "${XDG_CACHE_HOME:-$HOME/.cache}/p10k-instant-prompt-${(%):-%n}.zsh"
fi

# If you come from bash you might have to change your $PATH.
# export PATH=$HOME/bin:/usr/local/bin:$PATH

# Path to your oh-my-zsh installation.
export ZSH="$HOME/.oh-my-zsh"

# Set name of the theme to load --- if set to "random", it will
# load a random theme each time oh-my-zsh is loaded, in which case,
# to know which specific one was loaded, run: echo $RANDOM_THEME
# See https://github.com/robbyrussell/oh-my-zsh/wiki/Themes
# ZSH_THEME="powerlevel10k/powerlevel10k"
# ZSH_THEME="half-life"
# ZSH_THEME="sonicradish"
ZSH_THEME="half-life"

# Set list of themes to pick from when loading at random
# Setting this variable when ZSH_THEME=random will cause zsh to load
# a theme from this variable instead of looking in ~/.oh-my-zsh/themes/
# If set to an empty array, this variable will have no effect.
# ZSH_THEME_RANDOM_CANDIDATES=( "robbyrussell" "agnoster" )

# Uncomment the following line to use case-sensitive completion.
# CASE_SENSITIVE="true"

# Uncomment the following line to use hyphen-insensitive completion.
# Case-sensitive completion must be off. _ and - will be interchangeable.
# HYPHEN_INSENSITIVE="true"

# Uncomment the following line to disable bi-weekly auto-update checks.
# DISABLE_AUTO_UPDATE="true"

# Uncomment the following line to automatically update without prompting.
# DISABLE_UPDATE_PROMPT="true"

# Uncomment the following line to change how often to auto-update (in days).
# export UPDATE_ZSH_DAYS=13

# Uncomment the following line if pasting URLs and other text is messed up.
# DISABLE_MAGIC_FUNCTIONS=true

# Uncomment the following line to disable colors in ls.
# DISABLE_LS_COLORS="true"

# Uncomment the following line to disable auto-setting terminal title.
# DISABLE_AUTO_TITLE="true"

# Uncomment the following line to enable command auto-correction.
# ENABLE_CORRECTION="true"

# Uncomment the following line to display red dots whilst waiting for completion.
# COMPLETION_WAITING_DOTS="true"

# Uncomment the following line if you want to disable marking untracked files
# under VCS as dirty. This makes repository status check for large repositories
# much, much faster.
# DISABLE_UNTRACKED_FILES_DIRTY="true"

# Uncomment the following line if you want to change the command execution time
# stamp shown in the history command output.
# You can set one of the optional three formats:
# "mm/dd/yyyy"|"dd.mm.yyyy"|"yyyy-mm-dd"
# or set a custom format using the strftime function format specifications,
# see 'man strftime' for details.
# HIST_STAMPS="mm/dd/yyyy"

# Would you like to use another custom folder than $ZSH/custom?
# ZSH_CUSTOM=/path/to/new-custom-folder

# Which plugins would you like to load?
# Standard plugins can be found in ~/.oh-my-zsh/plugins/*
# Custom plugins may be added to ~/.oh-my-zsh/custom/plugins/
# Example format: plugins=(rails git textmate ruby lighthouse)
# Add wisely, as too many plugins slow down shell startup.
plugins=(git mercurial)

fpath=(${fpath:#/usr/share/zsh/site-functions})
[[ -r "$ZSH/oh-my-zsh.sh" ]] && source "$ZSH/oh-my-zsh.sh"

# Keep history even when Oh My Zsh is not installed.
HISTFILE="${HISTFILE:-$HOME/.zsh_history}"
HISTSIZE=50000
SAVEHIST=50000
setopt APPEND_HISTORY SHARE_HISTORY EXTENDED_HISTORY HIST_IGNORE_DUPS

# User configuration

# export MANPATH="/usr/local/man:$MANPATH"

# You may need to manually set your language environment
export LC_ALL=en_US.UTF-8
export LANG=en_US.UTF-8

# A tmux server started from a session without a login (e.g. Tailscale SSH)
# has no XDG_RUNTIME_DIR, and every pane inherits that. emacsclient then looks
# for the daemon's socket under /tmp instead of /run/user/$UID/emacs and exits 1.
if [[ -z "${XDG_RUNTIME_DIR:-}" && -d "/run/user/$UID" && -O "/run/user/$UID" ]]; then
  export XDG_RUNTIME_DIR="/run/user/$UID"
fi

# Edit in the outer Emacs when this terminal is a Ghostel buffer (directly or
# via the tmux client showing this pane), else in an `emacsclient -t' frame.
# The script decides per call; inherited variables go stale in tmux panes.
if command -v emacsclient >/dev/null 2>&1 && [[ -x ~/.config/emacs/scripts/ghostel-editor ]]; then
  export VISUAL=~/.config/emacs/scripts/ghostel-editor
  [[ -z "${EDITOR:-}" || "$EDITOR" == *emacsclient* ]] && export EDITOR="$VISUAL"
elif [[ -z "${VISUAL:-}" ]] && command -v emacsclient >/dev/null 2>&1; then
  export VISUAL='emacsclient -t'
fi

# Compilation flags
# export ARCHFLAGS="-arch x86_64"

# Set personal aliases, overriding those provided by oh-my-zsh libs,
# plugins, and themes. Aliases can be placed here, though oh-my-zsh
# users are encouraged to define aliases within the ZSH_CUSTOM folder.
# For a full list of active aliases, run `alias`.
#
# Example aliases
# alias zshconfig="mate ~/.zshrc"
# alias ohmyzsh="mate ~/.oh-my-zsh"
# POWERLEVEL10k_MODE='nerdfont-complete'
# POWERLEVEL10k_LEFT_PROMPT_ELEMENTS=(dir vcs status ssh)
# POWERLEVEL9K_LEFT_PROMPT_ELEMENTS=(dir vcs status ssh)
# POWERLEVEL10k_RIGHT_PROMPT_ELEMENTS=(status)
# POWERLEVEL9K_RIGHT_PROMPT_ELEMENTS=(status)
# POWERLEVEL10k_PROMPT_ADD_NEWLINE=true
# POWERLEVEL9K_VCS_BACKENDS=(git hg)

# To customize prompt, run `p10k configure` or edit ~/.p10k.zsh.
[[ ! -f ~/.p10k.zsh ]] || source ~/.p10k.zsh

if [ -d "$HOME/.zsh/pure" ]; then
    fpath+=($HOME/.zsh/pure);
    autoload -U promptinit;
    promptinit;
    prompt pure
fi

# Refresh cached tmux labels at shell state transitions, not during screen
# redraws.  preexec supplies the command that is about to take over the pane;
# precmd restores the repo-aware path label when the prompt returns.
if [[ -n "${TMUX:-}" && -n "${TMUX_PANE:-}" && -x "$HOME/.config/tmux/tmux-smart-label" ]]; then
    autoload -Uz add-zsh-hook

    _tmux_smart_label_precmd() {
        "$HOME/.config/tmux/tmux-smart-label" refresh "$TMUX_PANE" >/dev/null 2>&1 &!
    }

    _tmux_smart_label_preexec() {
        local -a command_words
        local command_name
        command_words=(${(z)1})
        command_name="${command_words[1]:-}"
        command_name="${command_name:t}"
        "$HOME/.config/tmux/tmux-smart-label" refresh "$TMUX_PANE" "$command_name" >/dev/null 2>&1 &!
    }

    add-zsh-hook precmd _tmux_smart_label_precmd
    add-zsh-hook preexec _tmux_smart_label_preexec
fi

if [ -d "/usr/local/opt/curl/bin" ]; then export PATH="/usr/local/opt/curl/bin:$PATH"; fi
# opam configuration
[[ ! -r "$HOME/.opam/opam-init/init.zsh" ]] || source "$HOME/.opam/opam-init/init.zsh" > /dev/null 2>&1
if [ -f "$HOME/.fzf.zsh" ]; then source "$HOME/.fzf.zsh"; fi

# Copy input to clipboard using OSC 52 (limit 74994 bytes)
clip() { # limit copy to 74994 bytes (OSC 52 limit)
  input_data=$(cat)
  encoded_data=$(printf '%s' "$input_data" | base64 | tr -d '\n')
  printf "\033]52;c;%s\a" "$encoded_data"
}

# Linux-only: Wayland/Sway env (stale sockets after sway restart, wlroots cursor fix)
if [[ "$OSTYPE" == linux-gnu* ]]; then
    if [ -n "$TMUX" ]; then
        local _runtime_dir="${XDG_RUNTIME_DIR:-/run/user/$UID}"
        export SWAYSOCK=$( (setopt nonomatch; ls -t "$_runtime_dir"/sway-ipc.*.sock 2>/dev/null | head -1) )
        local _wd=$( (setopt nonomatch; ls "$_runtime_dir"/wayland-* 2>/dev/null | grep -v lock | head -1) )
        if [ -n "$_wd" ]; then export WAYLAND_DISPLAY=$(basename "$_wd"); fi
    fi
    export WLR_NO_HARDWARE_CURSORS=1
fi
# PATH setup (kept before conda init so conda can prepend correctly)
if [ -r "$HOME/.cargo/env" ]; then
	source "$HOME/.cargo/env";
fi
if [ -d "/usr/local/sbin" ]; then export PATH="/usr/local/sbin:$PATH"; fi
if [ -d "/opt/homebrew" ]; then
    export PATH="/opt/homebrew/bin:/opt/homebrew/sbin:${PATH}";
fi
if [ -d "/opt/homebrew/opt/libiconv" ]; then
	 export PATH="/opt/homebrew/opt/libiconv/bin:${PATH}";
fi
if [ -d "$HOME/.local/homebrew" ]; then
    export PATH="$HOME/.local/homebrew/bin:$HOME/.local/homebrew/sbin:${PATH}";
fi
if type brew &> /dev/null; then
	typeset sqlite_prefix
	if sqlite_prefix="$(brew --prefix sqlite 2>/dev/null)"; then
		# Compiler flags only: DYLD_LIBRARY_PATH breaks Conda's bundled libraries.
		export LDFLAGS="-L$sqlite_prefix/lib"
		export CPPFLAGS="-I$sqlite_prefix/include"
		export PKG_CONFIG_PATH="$sqlite_prefix/lib/pkgconfig"
		export PATH="$sqlite_prefix/bin:$PATH";
	fi
	unset sqlite_prefix
fi
if [ -d "$HOME/.local/conda/bin" ]; then
	export PATH="$HOME/.local/conda/bin:${PATH}";
fi
if [ -d "/opt/conda/bin" ]; then
	export PATH="/opt/conda/bin:${PATH}";
fi
if [ -f "/opt/conda/etc/profile.d/conda.sh" ]; then
	. "/opt/conda/etc/profile.d/conda.sh"
fi
if [ -d "/opt/anaconda3/bin" ]; then
	export PATH="/opt/anaconda3/bin:${PATH}";
fi
if [ -d "$HOME/.local/homebrew/anaconda3" ]; then
	export PATH="$HOME/.local/homebrew/anaconda3/bin:${PATH}";
fi
if [ -d "/usr/local/cuda/bin" ]; then
	export PATH="/usr/local/cuda/bin:${PATH}";
fi
if [ -d "$HOME/.local/bin" ]; then export PATH="$HOME/.local/bin:$PATH"; fi

# >>> conda initialize >>>
# !! Contents within this block are managed by 'conda init' !!
# Deferred rather than eager: `conda shell.zsh hook` costs ~380ms and the
# `conda activate base` it emits costs ~310ms more, on every single shell.
# Both now land on the first `conda` call instead.  Safe here because base's
# prefix is /usr, so activating it never changed PATH or `python` anyway; the
# only delta is that CONDA_PREFIX/CONDA_DEFAULT_ENV stay unset until first use.
if [ -f "$HOME/miniforge3/bin/conda" ]; then
    _CONDA_BIN="$HOME/miniforge3/bin/conda"; _CONDA_SH="$HOME/miniforge3/etc/profile.d/conda.sh"
elif [ -f "/usr/bin/conda" ]; then
    _CONDA_BIN="/usr/bin/conda"; _CONDA_SH="/etc/profile.d/conda.sh"
elif [ -f "$HOME/.conda/bin/conda" ]; then
    _CONDA_BIN="$HOME/.conda/bin/conda"; _CONDA_SH="$HOME/.conda/etc/profile.d/conda.sh"
fi

if [ -n "$_CONDA_BIN" ]; then
    # Fix for system conda: env bins are placed mid-PATH (replacing /usr/bin)
    # instead of being prepended. Wrap conda to move the env bin to the front.
    # Must run *after* the hook has defined the real conda, otherwise the
    # functions[__wrapped_conda] capture below grabs the lazy stub instead.
    __conda_install_path_fix() {
        (( $+functions[__wrapped_conda] )) && return 0
        (( $+functions[conda] )) || return 0
        functions[__wrapped_conda]=$functions[conda]
        conda() {
            __wrapped_conda "$@"
            local ret=$?
            if [[ -n "$CONDA_PREFIX" && "$CONDA_PREFIX" != "/usr" && -d "$CONDA_PREFIX/bin" && "$PATH" != "$CONDA_PREFIX/bin:"* ]]; then
                local conda_bin="$CONDA_PREFIX/bin"
                PATH=":$PATH:"
                PATH="${PATH//":$conda_bin:"/":"}"
                PATH="${PATH#:}"
                PATH="${PATH%:}"
                export PATH="$conda_bin:$PATH"
            fi
            return $ret
        }
    }

    __conda_real_init() {
        # Drop the stub first, so a failed hook falls through to the real
        # binary on PATH rather than recursing back into this function.
        unfunction conda 2>/dev/null
        local __conda_setup
        if __conda_setup="$("$_CONDA_BIN" 'shell.zsh' 'hook' 2>/dev/null)"; then
            eval "$__conda_setup"
        elif [ -f "$_CONDA_SH" ]; then
            . "$_CONDA_SH"
        else
            export PATH="${_CONDA_BIN:h}:$PATH"
        fi
        __conda_install_path_fix
    }

    conda() { __conda_real_init; conda "$@" }
fi
# <<< conda initialize <<<
export ANDROID_HOME="$HOME/Library/Android/sdk"
export PATH="$PATH:$ANDROID_HOME/emulator:$ANDROID_HOME/platform-tools:$ANDROID_HOME/cmdline-tools/latest/bin"

# Tailscale in userspace mode, for one terminal at a time (tsu-up, tsu-on, tssh): see the file.
[[ -r "$HOME/.zsh/tailscale-userspace.zsh" ]] && source "$HOME/.zsh/tailscale-userspace.zsh"

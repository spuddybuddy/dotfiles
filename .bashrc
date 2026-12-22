#-*- Mode: Shell-script; -*-
# author: mark a. foltz <spuddybuddy@ubertuber.org>
# https://github.com/spuddybuddy/dotfiles

# Sourced for every shell.

# enable programmable completion features
if [ -f /etc/bash_completion ] && ! shopt -oq posix; then
      . /etc/bash_completion
fi

function source_if_readable() {
  [ -r $1 ] && source $1
}

source_if_readable $HOME/github/spuddybuddy/dotfiles/bash_logging.sh

mf_log "Executing $HOME/.bashrc"

# environment setup
source_if_readable $HOME/github/spuddybuddy/dotfiles/environment.sh

# Source functions and aliases, if we are in an interactive shell.
if [ -n "${PS1}"  ]; then
  source_if_readable /etc/bash_completion
  source_if_readable $HOME/github/spuddybuddy/dotfiles/aliases.sh
  
  # Set the prompt to something reasonable. Append to PROMPT_COMMAND (once)
  # instead of replacing it, so hooks added earlier (e.g. Rift's) keep running.
  case ";${PROMPT_COMMAND:-};" in
    *";myprompt;"*)
      ;;
    *)
      PROMPT_COMMAND="${PROMPT_COMMAND:+${PROMPT_COMMAND};}myprompt"
      ;;
  esac
  export PROMPT_COMMAND
  unset MAILCHECK
  unset noclobber
fi

source_if_readable $HOME/gob/dotfiles/.bashrc


# added by travis gem
[ -f /home/mfoltz/.travis/travis.sh ] && source /home/mfoltz/.travis/travis.sh

export SKIP_GCE_AUTH_FOR_GIT=1
alias gcert-cloudtop='gcert && ssh -t cloudtop gcert' # Added by pndmcp extension install script

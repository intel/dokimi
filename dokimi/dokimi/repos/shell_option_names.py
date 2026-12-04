# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Documented startup option names for literal shell invocations."""

# Zsh 5.9–5.9.2 Src/options.c includes canonical names and compatibility aliases.
# zshoptions(1) permits case and underscore normalization plus one `no` inversion.
ZSH_OPTIONS = frozenset("""
    aliases aliasfuncdef allexport alwayslastprompt alwaystoend appendcreate appendhistory autocd
    autocontinue autolist automenu autonamedirs autoparamkeys autoparamslash autopushd
    autoremoveslash autoresume badpattern banghist bareglobqual bashautolist bashrematch beep
    bgnice braceccl braceexpand bsdecho caseglob casematch casepaths cbases cdablevars cdsilent
    chasedots chaselinks checkjobs checkrunningjobs clobber clobberempty combiningchars
    completealiases completeinword continueonerror correct correctall cprecedences cshjunkiehistory
    cshjunkieloops cshjunkiequotes cshnullcmd cshnullglob debugbeforecmd dotglob dvorak emacs
    equals errexit errreturn evallineno exec extendedglob extendedhistory flowcontrol forcefloat
    functionargzero glob globalexport globalrcs globassign globcomplete globdots globstarshort
    globsubst hashall hashcmds hashdirs hashexecutablesonly hashlistall histallowclobber histappend
    histbeep histexpand histexpiredupsfirst histfcntllock histfindnodups histignorealldups
    histignoredups histignorespace histlexwords histnofunctions histnostore histreduceblanks
    histsavebycopy histsavenodups histsubstpattern histverify hup ignorebraces ignoreclosebraces
    ignoreeof incappendhistory incappendhistorytime interactive interactivecomments ksharrays
    kshautoload kshglob kshoptionprint kshtypeset kshzerosubscript listambiguous listbeep
    listpacked listrowsfirst listtypes localloops localoptions localpatterns localtraps log login
    longlistjobs magicequalsubst mailwarn mailwarning markdirs menucomplete monitor multibyte
    multifuncdef multios nomatch notify nullglob numericglobsort octalzeroes onecmd overstrike
    pathdirs pathscript physical pipefail posixaliases posixargzero posixbuiltins posixcd
    posixidentifiers posixjobs posixstrings posixtraps printeightbit printexitvalue privileged
    promptbang promptcr promptpercent promptsp promptsubst promptvars pushdignoredups pushdminus
    pushdsilent pushdtohome rcexpandparam rcquotes rcs recexact rematchpcre restricted rmstarsilent
    rmstarwait sharehistory shfileexpansion shglob shinstdin shnullcmd shoptionletters shortloops
    shortrepeat shwordsplit singlecommand singlelinezle sourcetrace stdin sunkeyboardhack trackall
    transientrprompt trapsasync typesetsilent typesettounset unset verbose vi warncreateglobal
    warnnestedvar xtrace zle
""".split())

# Bash 5.2–5.3 set -o and shopt, from builtins/set.def and builtins/shopt.def.
BASH_SET_OPTIONS = frozenset("""
    allexport braceexpand emacs errexit errtrace functrace hashall histexpand history ignoreeof
    interactive-comments keyword monitor noclobber noexec noglob nolog notify nounset onecmd
    physical pipefail posix privileged verbose vi xtrace
""".split())

BASH_SHOPT_OPTIONS = frozenset("""
    array_expand_once assoc_expand_once autocd bash_source_fullpath cdable_vars cdspell checkhash
    checkjobs checkwinsize cmdhist compat31 compat32 compat40 compat41 compat42 compat43 compat44
    complete_fullquote direxpand dirspell dotglob execfail expand_aliases extdebug extglob extquote
    failglob force_fignore globasciiranges globskipdots globstar gnu_errfmt histappend histreedit
    histverify hostcomplete huponexit inherit_errexit interactive_comments lastpipe lithist
    localvar_inherit localvar_unset login_shell mailwarn no_empty_cmd_completion nocaseglob
    nocasematch noexpand_translation nullglob patsub_replacement progcomp progcomp_alias promptvars
    restricted_shell shift_verbose sourcepath syslog_history varredir_close xpg_echo
""".split())

# Names exposed by Dash 0.5.12 set -o in addition to the Bash-compatible ones.
SH_SET_OPTIONS = BASH_SET_OPTIONS | {"debug", "interactive", "stdin"}

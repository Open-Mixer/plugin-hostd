/* SPDX-License-Identifier: GPL-3.0-or-later */
/* The search settings (#212): lv2_path defaults to Zynthian's own LV2_PATH and then the lib64 folders, $LV2_PATH stands
 * in for it, lv2_extra is searched after it, and $CLAP_PATH is searched before the CLAP default, not instead of it.
 * The descriptions store's ask (#246): ask_unknown is auto by default, 1 and 0 are its other words, and conf_check refuses
 * any other, as it refuses a placement it does not know. A setting that does not fit is refused and keeps its value, and
 * settings that hold a string without its NUL are a broken invariant: the process stops there. */

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <limits.h>
#include <signal.h>
#include <sys/wait.h>
#include <unistd.h>

#include "conf.h"

static int failures;

static void check(int ok, const char *what)
{
    if (!ok)
    {
        failures++;
        printf("FAIL conf: %s\n", what);
    }
}

/* the position of a directory in a list, -1 when it is not a whole entry of it */
static int where(const char *list, const char *dir)
{
    char copy[PATH_MAX * 2], *entry, *save = NULL;
    int k = 0;

    snprintf(copy, sizeof(copy), "%s", list);
    for (entry = strtok_r(copy, ":", &save); entry; entry = strtok_r(NULL, ":", &save), k++)
        if (!strcmp(entry, dir))
            return k;
    return -1;
}

/* list starts with the folders of head, a whole folder each: head is followed by the end of list or a ':' */
static int starts_with_dirs(const char *list, const char *head)
{
    const size_t n = strlen(head);

    return !strncmp(list, head, n) && (list[n] == '\0' || list[n] == ':');
}

/* conf_merge_extra on settings whose pin_mode holds no NUL, in a child: the signal that ended it, 0 when none did */
static int signal_of_unterminated(void)
{
    int status = 0;
    pid_t child;

    fflush(NULL);
    child = fork();
    if (child == 0)
    {
        conf_t conf;

        conf_defaults(&conf);
        memset(conf.pin_mode, 'x', sizeof(conf.pin_mode));
        conf_merge_extra(&conf);
        _exit(0);
    }
    if (child < 0 || waitpid(child, &status, 0) != child)
        return -1;
    return WIFSIGNALED(status) ? WTERMSIG(status) : 0;
}

int main(void)
{
    conf_t conf;
    static const char *const zynthian[] = { "/usr/lib/lv2", "/usr/lib/aarch64-linux-gnu/lv2", "/usr/local/lib/lv2",
                                            "/usr/local/lib/aarch64-linux-gnu/lv2" };
    int k, last = -1;

    unsetenv("LV2_PATH");
    unsetenv("CLAP_PATH");
    conf_defaults(&conf);
    check(starts_with_dirs(conf.lv2_path, "~/.lv2:/usr/lib/lv2"), "the LV2 default starts at lilv's ~/.lv2, then /usr/lib/lv2");
    for (k = 0; k < 4; k++)
    {
        int at = where(conf.lv2_path, zynthian[k]);

        check(at > last, zynthian[k]);
        last = at;
    }
    check(where(conf.lv2_path, "/usr/lib/arm-linux-gnueabihf/lv2") >= 0, "the 32-bit Pi multiarch folder");
    check(where(conf.lv2_path, "/usr/lib/x86_64-linux-gnu/lv2") >= 0, "the x86_64 multiarch folder");
    check(where(conf.lv2_path, "/usr/lib64/lv2") > where(conf.lv2_path, "/usr/local/lib/aarch64-linux-gnu/lv2"),
          "lib64 folders come after Zynthian's four");
    /* the default is the list plugin-hostd-protocol declares, never a copy of it here; it starts at ~/.clap, then
     * /usr/lib/clap */
    check(!strcmp(conf.clap_path, PHD_DEFAULT_CLAP_PATH), "clap_path defaults to the declared PHD_DEFAULT_CLAP_PATH");
    check(starts_with_dirs(conf.clap_path, "~/.clap:/usr/lib/clap"),
          "clap_path defaults to ~/.clap, then /usr/lib/clap");
    check(!*conf.lv2_extra, "lv2_extra is empty by default");
    {
        char home[] = "/home/conf-test", want[] = "/home/conf-test/.lv2:/usr/lib/lv2";

        setenv("HOME", home, 1);
        check(conf_merge_extra(&conf) == 0 && starts_with_dirs(conf.lv2_path, want),
              "no extra leaves lv2_path as it is, but for the ~ folder, which is under $HOME");
        check(!strchr(conf.lv2_path, '~'), "no ~ is left in lv2_path: the bundle search opens a folder as written");
    }

    setenv("LV2_PATH", "/site/lv2", 1);
    conf_defaults(&conf);
    check(!strcmp(conf.lv2_path, "/site/lv2"), "$LV2_PATH stands in for the default list");
    snprintf(conf.lv2_extra, sizeof(conf.lv2_extra), "/zynthian/plugins/lv2:/zynthian/presets/lv2");
    check(conf_merge_extra(&conf) == 0 && !strcmp(conf.lv2_path, "/site/lv2:/zynthian/plugins/lv2:/zynthian/presets/lv2"),
          "lv2_extra is searched after lv2_path");
    conf_defaults(&conf);
    memset(conf.lv2_extra, 'e', sizeof(conf.lv2_extra) - 1);
    check(conf_merge_extra(&conf) == -1 && !strcmp(conf.lv2_path, "/site/lv2"),
          "an lv2_extra that does not fit after lv2_path is refused, and lv2_path keeps its value");
    unsetenv("LV2_PATH");
    check(signal_of_unterminated() == SIGABRT, "settings with a string that holds no NUL stop the process");

    setenv("CLAP_PATH", "/site/clap", 1);
    conf_defaults(&conf);
    check(starts_with_dirs(conf.clap_path, "/site/clap") &&
              !strcmp(conf.clap_path + strlen("/site/clap:"), PHD_DEFAULT_CLAP_PATH),
          "$CLAP_PATH is searched before the default");
    unsetenv("CLAP_PATH");

    conf_defaults(&conf);
    check(!strcmp(conf.ask_unknown, "auto") && conf_check(&conf) == 0, "ask_unknown is auto by default, and accepted");
    {
        static const char *const good[] = { "auto", "1", "0" }, *const bad[] = { "yes", "on", "2", "", "Auto" };

        for (k = 0; k < 3; k++)
        {
            snprintf(conf.ask_unknown, sizeof(conf.ask_unknown), "%s", good[k]);
            check(conf_check(&conf) == 0, good[k]);
        }
        for (k = 0; k < 5; k++)
        {
            snprintf(conf.ask_unknown, sizeof(conf.ask_unknown), "%s", bad[k]);
            if (conf_check(&conf) == 0)
                check(0, bad[k]);
        }
    }

    /* an integer setting holds a whole number and nothing else (plugin-hostd#146 3): a word that is not one is a bad
     * setting, not 0 */
    {
        static const char *const bad[] = { "checkpoint_ms abc\n", "checkpoint_ms 5x\n", "checkpoint_ms \n" };
        char path[] = "/tmp/plugin-hostd-conf-test.XXXXXX";
        int fd = mkstemp(path);

        for (k = 0; fd >= 0 && k < 3; k++)
        {
            FILE *f = fopen(path, "w");

            fputs(bad[k], f);
            fclose(f);
            conf_defaults(&conf);
            check(conf_load(&conf, path, 1) != 0, bad[k]);
        }
        /* a name no row declares, and a word longer than its setting: refused, the setting keeping its value */
        {
            static const char *const line[] = { "no_such_setting 1\n",
                                                "pin_mode a-word-that-is-longer-than-the-size-of-a-word-setting\n" };

            for (k = 0; fd >= 0 && k < 2; k++)
            {
                conf_t before;
                FILE *f = fopen(path, "w");

                fputs(line[k], f);
                fclose(f);
                conf_defaults(&before);
                conf_defaults(&conf);
                check(conf_load(&conf, path, 1) != 0 && !strcmp(conf.pin_mode, before.pin_mode), line[k]);
            }
        }
        /* a line longer than the reader's buffer is refused whole: its tail is never read as a setting of its own */
        {
            FILE *f = fopen(path, "w");
            int n;

            fputc('#', f);
            for (n = 1; n < PATH_MAX * 2 + 64 - 1; n++)
                fputc('x', f);
            fputs("checkpoint_ms 5\n", f);
            fclose(f);
            conf_defaults(&conf);
            check(conf_load(&conf, path, 1) != 0 && conf.checkpoint_ms != 5,
                  "an overlong line is refused, its tail not read as checkpoint_ms 5");
        }
        if (fd >= 0)
        {
            close(fd);
            unlink(path);
        }
        check(fd >= 0, "a scratch file for the conf");
    }

    if (failures)
        printf("conf: %d failed\n", failures);
    else
        printf("ok   conf_test\n");
    return failures ? 1 : 0;
}

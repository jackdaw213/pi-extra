/*
 * idlewatch: one line per input-idle transition, for game-control's takeover pause.
 *
 *   idlewatch [TIMEOUT_MS]        default 200
 *
 * Output on stdout, one line per event, unix time with 3 decimals:
 *   <time> idle     no input for TIMEOUT_MS
 *   <time> input    input again after an idle period
 *
 * Input from every source counts: the operator, and game-control's own injected
 * input. input/takeover.py tells them apart.
 *
 * Uses ext-idle-notify-v1 get_input_idle_notification (protocol version 2). Its
 * idle state ignores idle inhibitors, such as a playing video. The version 1 idle
 * notification honours inhibitors, so it is refused: the takeover watch would
 * never see the operator go idle.
 *
 * Build: input/takeover.py builds it on demand (see index.ts, buildIdlewatch).
 * The protocol headers are generated at build time by wayland-scanner from
 * ext-idle-notify-v1.xml; nothing generated is committed.
 *
 * Exit status: 0 stdout closed by the reader; 1 usage or no Wayland display;
 * 2 no idle notifier or no seat; 3 notifier offers version 1 only; 4 the
 * compositor closed the connection.
 */

#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <wayland-client.h>

#include "ext-idle-notify-v1-client-protocol.h"

#define DEFAULT_TIMEOUT_MS 200UL
#define MAX_TIMEOUT_MS 600000UL

static struct wl_seat *seat;
static struct ext_idle_notifier_v1 *notifier;
static uint32_t notifier_version;

static double now_seconds(void)
{
	struct timespec ts;
	clock_gettime(CLOCK_REALTIME, &ts);
	return (double)ts.tv_sec + (double)ts.tv_nsec / 1e9;
}

/* Print one event. A closed stdout means the reader is gone: stop quietly. */
static void report(const char *what)
{
	if (printf("%.3f %s\n", now_seconds(), what) < 0 || fflush(stdout) != 0)
		exit(0);
}

static void registry_global(void *data, struct wl_registry *registry, uint32_t name,
			    const char *iface, uint32_t version)
{
	(void)data;
	if (!seat && strcmp(iface, wl_seat_interface.name) == 0)
		seat = wl_registry_bind(registry, name, &wl_seat_interface, 1);
	if (!notifier && strcmp(iface, ext_idle_notifier_v1_interface.name) == 0) {
		notifier_version = version < 2 ? version : 2;
		notifier = wl_registry_bind(registry, name, &ext_idle_notifier_v1_interface,
					    notifier_version);
	}
}

static void registry_global_remove(void *data, struct wl_registry *registry, uint32_t name)
{
	(void)data;
	(void)registry;
	(void)name;
}

static const struct wl_registry_listener registry_listener = {
	.global = registry_global,
	.global_remove = registry_global_remove,
};

static void notification_idled(void *data, struct ext_idle_notification_v1 *notification)
{
	(void)data;
	(void)notification;
	report("idle");
}

static void notification_resumed(void *data, struct ext_idle_notification_v1 *notification)
{
	(void)data;
	(void)notification;
	report("input");
}

static const struct ext_idle_notification_v1_listener notification_listener = {
	.idled = notification_idled,
	.resumed = notification_resumed,
};

int main(int argc, char **argv)
{
	unsigned long timeout_ms = DEFAULT_TIMEOUT_MS;

	if (argc > 2) {
		fprintf(stderr, "usage: idlewatch [TIMEOUT_MS]\n");
		return 1;
	}
	if (argc == 2) {
		char *end = NULL;
		errno = 0;
		timeout_ms = strtoul(argv[1], &end, 10);
		if (errno || end == argv[1] || *end != '\0' || timeout_ms < 1 ||
		    timeout_ms > MAX_TIMEOUT_MS) {
			fprintf(stderr, "idlewatch: TIMEOUT_MS must be 1..%lu\n", MAX_TIMEOUT_MS);
			return 1;
		}
	}

	struct wl_display *display = wl_display_connect(NULL);
	if (!display) {
		fprintf(stderr, "idlewatch: no Wayland display (WAYLAND_DISPLAY, XDG_RUNTIME_DIR)\n");
		return 1;
	}
	struct wl_registry *registry = wl_display_get_registry(display);
	wl_registry_add_listener(registry, &registry_listener, NULL);
	if (wl_display_roundtrip(display) < 0) {
		fprintf(stderr, "idlewatch: the compositor did not answer the registry request\n");
		return 1;
	}
	if (!seat || !notifier) {
		fprintf(stderr, "idlewatch: the compositor has no ext-idle-notify-v1 notifier or no seat\n");
		return 2;
	}
	if (notifier_version < 2) {
		fprintf(stderr, "idlewatch: ext-idle-notify v%u has no input-idle notification (v2 needed)\n",
			notifier_version);
		return 3;
	}

	struct ext_idle_notification_v1 *notification =
		ext_idle_notifier_v1_get_input_idle_notification(notifier, (uint32_t)timeout_ms, seat);
	ext_idle_notification_v1_add_listener(notification, &notification_listener, NULL);

	while (wl_display_dispatch(display) != -1)
		;
	fprintf(stderr, "idlewatch: the compositor closed the connection\n");
	return 4;
}

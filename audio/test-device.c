/* test-device: a stand-in sound card for test-bus.py, on its throwaway
 * PipeWire only. It's a PipeWire device with the properties given (a USB
 * port's device.bus-path, a model's ids), and a silent output (a null sink)
 * that belongs to it, as WirePlumber's ALSA monitor makes them for a real
 * card. Both go when it ends: a card unplugged.
 *
 *     test-device DEVICE-PROPS NODE-PROPS     (each a PipeWire properties object)
 *
 * It prints the device's id once PipeWire has it.
 */
#include <errno.h>
#include <signal.h>
#include <stdio.h>

#include <pipewire/pipewire.h>
#include <spa/monitor/device.h>
#include <spa/monitor/utils.h>
#include <spa/utils/hook.h>

struct data {
	struct pw_main_loop *loop;
	struct pw_core *core;
	struct spa_hook core_listener;
	struct spa_device device;
	struct spa_hook_list hooks;
	struct pw_properties *props;
	struct pw_proxy *proxy;
	struct spa_hook proxy_listener;
	const char *node_props;
	struct pw_proxy *node;
};

static int device_add_listener(void *object, struct spa_hook *listener,
			       const struct spa_device_events *events, void *data)
{
	struct data *d = object;
	struct spa_hook_list save;
	struct spa_device_info info = SPA_DEVICE_INFO_INIT();

	spa_hook_list_isolate(&d->hooks, &save, listener, events, data);
	info.change_mask = SPA_DEVICE_CHANGE_MASK_PROPS;
	info.props = &d->props->dict;
	spa_device_emit_info(&d->hooks, &info);
	spa_hook_list_join(&d->hooks, &save);
	return 0;
}

static int device_sync(void *object, int seq)
{
	struct data *d = object;
	spa_device_emit_result(&d->hooks, seq, 0, 0, NULL);
	return 0;
}

static int device_enum_params(void *object, int seq, uint32_t id, uint32_t start, uint32_t num,
			      const struct spa_pod *filter)
{
	return -ENOTSUP;
}

static int device_set_param(void *object, uint32_t id, uint32_t flags, const struct spa_pod *param)
{
	return -ENOTSUP;
}

static const struct spa_device_methods device_methods = {
	SPA_VERSION_DEVICE_METHODS,
	.add_listener = device_add_listener,
	.sync = device_sync,
	.enum_params = device_enum_params,
	.set_param = device_set_param,
};

/* The device has its id: now its output, which says so (device.id). */
static void device_bound(void *data, uint32_t global_id)
{
	struct data *d = data;
	struct pw_properties *props;

	if (d->node != NULL)
		return;
	props = pw_properties_new_string(d->node_props);
	pw_properties_set(props, "factory.name", "support.null-audio-sink");
	pw_properties_setf(props, "device.id", "%u", global_id);
	d->node = pw_core_create_object(d->core, "adapter", PW_TYPE_INTERFACE_Node, PW_VERSION_NODE,
					&props->dict, 0);
	pw_properties_free(props);
	printf("%u\n", global_id);
	fflush(stdout);
}

static const struct pw_proxy_events proxy_events = {
	PW_VERSION_PROXY_EVENTS,
	.bound = device_bound,
};

static void core_error(void *data, uint32_t id, int seq, int res, const char *message)
{
	struct data *d = data;
	fprintf(stderr, "test-device: %s\n", message);
	if (id == PW_ID_CORE)
		pw_main_loop_quit(d->loop);
}

static const struct pw_core_events core_events = {
	PW_VERSION_CORE_EVENTS,
	.error = core_error,
};

static void quit(void *data, int signal_number)
{
	pw_main_loop_quit(((struct data *)data)->loop);
}

int main(int argc, char *argv[])
{
	struct data d = { 0 };
	struct pw_context *context;

	if (argc != 3) {
		fprintf(stderr, "usage: test-device DEVICE-PROPS NODE-PROPS\n");
		return 2;
	}
	pw_init(&argc, &argv);
	d.loop = pw_main_loop_new(NULL);
	pw_loop_add_signal(pw_main_loop_get_loop(d.loop), SIGTERM, quit, &d);
	pw_loop_add_signal(pw_main_loop_get_loop(d.loop), SIGINT, quit, &d);
	context = pw_context_new(pw_main_loop_get_loop(d.loop), NULL, 0);
	d.core = pw_context_connect(context, NULL, 0);
	if (d.core == NULL) {
		perror("test-device: can't connect to PipeWire");
		return 1;
	}
	pw_core_add_listener(d.core, &d.core_listener, &core_events, &d);
	d.props = pw_properties_new_string(argv[1]);
	d.node_props = argv[2];
	spa_hook_list_init(&d.hooks);
	d.device.iface = SPA_INTERFACE_INIT(SPA_TYPE_INTERFACE_Device, SPA_VERSION_DEVICE, &device_methods, &d);
	d.proxy = pw_core_export(d.core, SPA_TYPE_INTERFACE_Device, &d.props->dict, &d.device, 0);
	if (d.proxy == NULL) {
		perror("test-device: can't export the device");
		return 1;
	}
	pw_proxy_add_listener(d.proxy, &d.proxy_listener, &proxy_events, &d);
	pw_main_loop_run(d.loop);

	if (d.node != NULL)
		pw_proxy_destroy(d.node);
	pw_proxy_destroy(d.proxy);
	pw_core_disconnect(d.core);
	pw_context_destroy(context);
	pw_main_loop_destroy(d.loop);
	pw_properties_free(d.props);
	pw_deinit();
	return 0;
}

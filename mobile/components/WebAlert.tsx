import { useEffect, useRef, useSyncExternalStore } from "react";
import { Alert, type AlertButton, Modal, Platform, Pressable, ScrollView, StyleSheet, Text, View } from "react-native";
import { Button } from "./Button";
import { COLORS, RADII, SPACING, TYPE } from "../theme/tokens";

interface Entry {
  id: number;
  title: string;
  message?: string;
  buttons: AlertButton[];
  onDismiss?: () => void;
}

const queue: Entry[] = [];
let nextId = 0;
let notify: (() => void) | undefined;

function subscribe(listener: () => void) {
  notify = listener;
  return () => { notify = undefined; };
}

function current() {
  return queue[0];
}

export function installWebAlert() {
  if (Platform.OS !== "web") return;
  Alert.alert = (title, message, buttons, options) => {
    const choices = buttons?.length ? buttons : [{ text: "OK" }];
    queue.push({
      id: ++nextId, title, message, onDismiss: options?.onDismiss,
      buttons: [
        ...choices.filter(b => b.style !== "cancel"),
        ...choices.filter(b => b.style === "cancel"),
      ],
    });
    notify?.();
  };
}

export function WebAlert() {
  const entry = useSyncExternalStore(subscribe, current, () => undefined);
  const afterClose = useRef<(() => void) | undefined>(undefined);

  // Run the action after React has removed the previous modal.
  useEffect(() => {
    const action = afterClose.current;
    afterClose.current = undefined;
    action?.();
  }, [entry]);

  if (!entry) return null;
  const { title, message, buttons } = entry;

  function close(action?: () => void) {
    if (current() !== entry) return;
    queue.shift();
    afterClose.current = action;
    notify?.();
  }

  function dismiss() {
    const cancel = buttons.find(b => b.style === "cancel");
    if (cancel) close(cancel.onPress);
    else if (buttons.length === 1) close(buttons[0].onPress ?? entry?.onDismiss);
  }

  return (
    <Modal key={entry.id} transparent visible onRequestClose={dismiss}
      onShow={() => typeof document !== "undefined" && document.querySelector<HTMLElement>("#web-alert [role=button], #web-alert button")?.focus()}>
      <View style={styles.center}>
        <Pressable accessible={false} style={StyleSheet.absoluteFill} onPress={dismiss} testID="alert-outside" />
        <View accessible nativeID="web-alert" role="alertdialog" accessibilityLabel={[title, message].filter(Boolean).join(". ")} style={styles.card}>
          <ScrollView contentContainerStyle={styles.content}>
            <Text style={styles.title}>{title}</Text>
            {!!message && <Text style={styles.message}>{message}</Text>}
            {buttons.map((button, index) => (
              <Button key={index} label={button.text ?? "OK"} fullWidth
                variant={button.style === "cancel" ? "ghost" : button.style === "destructive" ? "destructive" : "primary"}
                onPress={() => close(button.onPress)} />
            ))}
          </ScrollView>
        </View>
      </View>
    </Modal>
  );
}

const styles = StyleSheet.create({
  center: { flex: 1, justifyContent: "center", alignItems: "center", padding: SPACING.md, backgroundColor: COLORS.overlay },
  card: { width: "100%", maxWidth: 420, maxHeight: "90%", backgroundColor: COLORS.bgElevated, borderRadius: RADII.lg, overflow: "hidden" },
  content: { padding: SPACING.lg, gap: SPACING.sm },
  title: { ...TYPE.title, color: COLORS.text },
  message: { ...TYPE.body, color: COLORS.textMuted, marginBottom: SPACING.sm },
});

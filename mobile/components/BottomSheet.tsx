import type { ReactNode } from "react";
import { Modal, StyleSheet, View } from "react-native";
import { COLORS, RADII } from "../theme/tokens";
import { useReducedMotion } from "./useReducedMotion";

export function BottomSheet({ visible, onClose, children }: {
  visible: boolean;
  onClose: () => void;
  children: ReactNode;
}) {
  const reducedMotion = useReducedMotion();
  return (
    <Modal visible={visible} animationType={reducedMotion ? "none" : "slide"} transparent onRequestClose={onClose}>
      <View style={styles.backdrop}>
        <View style={styles.sheet} accessibilityViewIsModal>{children}</View>
      </View>
    </Modal>
  );
}

const styles = StyleSheet.create({
  backdrop: { flex: 1, justifyContent: "flex-end", backgroundColor: "rgba(0,0,0,0.55)" },
  sheet: {
    maxHeight: "92%",
    backgroundColor: COLORS.canvas,
    borderTopLeftRadius: RADII.lg,
    borderTopRightRadius: RADII.lg,
    borderWidth: 1,
    borderColor: COLORS.border,
    width: "100%",
    maxWidth: 560,
    alignSelf: "center",
  },
});

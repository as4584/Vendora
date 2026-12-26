/** A label drawn from the printer's own instructions, so the screen and the paper match. */
import { memo } from "react";
import { Platform, StyleSheet, View } from "react-native";
import Svg, { Rect, Text as SvgText } from "react-native-svg";
import type { LabelDrawing } from "../services/variants";

const FONT = Platform.select({ android: "sans-serif", web: "Helvetica, Arial, sans-serif", default: "Helvetica" });

export const LabelPreview = memo(function LabelPreview({ label, width, testID }: {
  label: LabelDrawing; width: number; testID?: string;
}) {
  const height = width * label.height / label.width;
  const words = label.ops.flatMap(op => op.text === undefined ? [] : [op.text]);
  return (
    <View testID={testID} accessible accessibilityRole="image" accessibilityLabel={`Label: ${words.join(", ")}`}
      style={[styles.paper, { width, height, borderRadius: Math.max(3, width * 0.025) }]}>
      <Svg width={width} height={height} viewBox={`0 0 ${label.width * 72} ${label.height * 72}`}>
        {label.ops.map((op, i) => op.text === undefined
          ? <Rect key={i} x={op.x * 72} y={op.y * 72} width={op.w * 72} height={op.h * 72} fill="#000000" />
          : (
            <SvgText key={i} x={op.x * 72} y={op.y * 72} fontSize={op.size} fontWeight={op.bold ? "700" : "400"}
              fontFamily={FONT} textLength={op.w * 72} lengthAdjust="spacingAndGlyphs" fill="#000000">{op.text}</SvgText>
          ))}
      </Svg>
    </View>
  );
});

const styles = StyleSheet.create({
  paper: {
    backgroundColor: "#FFFFFF", overflow: "hidden",
    shadowColor: "#000000", shadowOpacity: 0.35, shadowRadius: 14, shadowOffset: { width: 0, height: 6 }, elevation: 6,
  },
});

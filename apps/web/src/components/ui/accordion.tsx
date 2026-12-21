import { Accordion as BaseAccordion } from "@base-ui/react/accordion";
import type * as React from "react";
import { cn } from "@/lib/utils";
import { DittoIcon } from "./ditto-icon";

function Accordion({ ...props }: React.ComponentProps<typeof BaseAccordion.Root>) {
	return <BaseAccordion.Root data-slot="accordion" {...props} />;
}

function AccordionItem({ className, ...props }: React.ComponentProps<typeof BaseAccordion.Item>) {
	return (
		<BaseAccordion.Item
			data-slot="accordion-item"
			className={cn("border-b border-(--border-subtle)", className)}
			{...props}
		/>
	);
}

function AccordionTrigger({ className, children, ...props }: React.ComponentProps<typeof BaseAccordion.Trigger>) {
	return (
		<BaseAccordion.Header className="m-0 flex">
			<BaseAccordion.Trigger
				data-slot="accordion-trigger"
				className={cn(
					"group flex flex-1 items-center justify-between gap-2 py-2.5 text-left text-xs font-medium text-(--text-primary) transition-colors hover:text-(--text-primary)",
					"focus-visible:outline-2 focus-visible:outline-(--border-focus) focus-visible:outline-offset-2",
					className,
				)}
				{...props}
			>
				<span className="min-w-0 flex-1">{children}</span>
				<DittoIcon
					name="caret-down"
					size={13}
					className="shrink-0 text-(--text-tertiary) transition-transform duration-150 group-data-[panel-open]:rotate-180"
				/>
			</BaseAccordion.Trigger>
		</BaseAccordion.Header>
	);
}

function AccordionContent({ className, children, ...props }: React.ComponentProps<typeof BaseAccordion.Panel>) {
	return (
		<BaseAccordion.Panel
			data-slot="accordion-content"
			className={cn("overflow-hidden pb-3 text-xs text-(--text-secondary)", className)}
			{...props}
		>
			{children}
		</BaseAccordion.Panel>
	);
}

export { Accordion, AccordionContent, AccordionItem, AccordionTrigger };

// shadcn/ui Dialog pattern (MIT), Radix handles focus trapping and restoration.
import * as Primitive from "@radix-ui/react-dialog";
import { X } from "lucide-react";
import type { ReactNode } from "react";
export function Dialog({
  open,
  onOpenChange,
  title,
  description,
  children,
  className = "",
}: {
  open: boolean;
  onOpenChange: (value: boolean) => void;
  title: string;
  description?: string;
  children: ReactNode;
  className?: string;
}) {
  return (
    <Primitive.Root open={open} onOpenChange={onOpenChange}>
      <Primitive.Portal>
        <Primitive.Overlay className="dialog-overlay" />
        <Primitive.Content
          className={`dialog-content ${className}`}
          aria-describedby={description ? undefined : undefined}
        >
          <header className="dialog-heading">
            <div>
              <Primitive.Title>{title}</Primitive.Title>
              {description ? (
                <Primitive.Description>{description}</Primitive.Description>
              ) : (
                <Primitive.Description className="sr-only">
                  Review the details, then save or close this dialog.
                </Primitive.Description>
              )}
            </div>
            <Primitive.Close
              className="button button-ghost button-icon"
              aria-label={`Close ${title}`}
            >
              <X size={20} />
            </Primitive.Close>
          </header>
          {children}
        </Primitive.Content>
      </Primitive.Portal>
    </Primitive.Root>
  );
}
